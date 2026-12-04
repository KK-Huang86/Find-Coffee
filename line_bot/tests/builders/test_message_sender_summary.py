"""多筆結果：DB 沒有且帶 Nearby 摘要的店家直接以摘要組卡（lazy-detail-nearby-new-api）"""
import threading

import pytest
from unittest.mock import MagicMock, patch

from django.utils import timezone

from cafe.models import Cafe
from cafe.tests.factories import CafeFactory
from integrations.google.api import GoogleAPI
from line_bot.builders.message_sender import LineMessageBuilder
from line_bot.builders.shop_flex_message import FlexMessageBuilder
from line_bot.constants import QUOTA_EXCEEDED

GET_OR_CREATE = 'line_bot.builders.message_sender.LineMessageBuilder._get_or_create_shop_info'


def _summary(pid, name=None):
    return {
        'place_id': pid,
        'name': name or f'摘要{pid}',
        'address': '台北市中正區晉江街10號',
        'rating': 4.5,
        'user_ratings_total': 100,
        'opening_hours': ['星期一: 09:00 – 18:00'],
        'google_maps': f'https://maps.google.com/?cid={pid}',
        'photo_name': f'places/{pid}/photos/ref',
        'is_summary': True,
    }


def _shop(pid, with_summary=True):
    shop = {'place_id': pid, 'name': f'摘要{pid}', 'rating': 4.5, 'weighted_rating': 4.4}
    if with_summary:
        shop['summary'] = _summary(pid)
    return shop


def _user():
    user = MagicMock()
    user.id = 'user1'
    return user


@pytest.mark.django_db
class TestSendShopResultUsesSummary:

    def _send(self, shops, get_or_create_return=(None, None)):
        api = MagicMock()
        with patch(GET_OR_CREATE, return_value=get_or_create_return) as mock_get, \
             patch('line_bot.builders.message_sender.connections'), \
             patch.object(LineMessageBuilder, '_resolve_photo_urls_concurrently', return_value={}) as mock_resolve, \
             patch.object(FlexMessageBuilder, 'create_shop_flex_message', return_value={'type': 'bubble'}) as mock_flex:
            LineMessageBuilder.send_shop_result(api, 'tok', shops, _user())
        return api, mock_get, mock_resolve, mock_flex

    def test_all_missing_with_summary_skips_detail(self):
        before = Cafe.objects.count()

        api, mock_get, mock_resolve, _ = self._send([_shop('p1'), _shop('p2'), _shop('p3')])

        mock_get.assert_not_called()
        assert Cafe.objects.count() == before
        infos = mock_resolve.call_args.args[0]
        assert infos == [_summary('p1'), _summary('p2'), _summary('p3')]
        api.reply_message.assert_called_once()
        assert len(api.reply_message.call_args.args[0].messages) == 3

    def test_does_not_consume_detail_quota_or_call_detail(self):
        """不 patch _get_or_create_shop_info，走真實 helper，確認額度與 Places Detail 都沒被碰到"""
        api = MagicMock()
        with patch('line_bot.handlers.helpers.ApiUsageService.try_increment_detail_calls', return_value=True) as mock_quota, \
             patch.object(GoogleAPI, 'get_shop_detail', return_value={}) as mock_detail, \
             patch('line_bot.builders.message_sender.connections'), \
             patch.object(LineMessageBuilder, '_resolve_photo_urls_concurrently', return_value={}), \
             patch.object(FlexMessageBuilder, 'create_shop_flex_message', return_value={'type': 'bubble'}):
            LineMessageBuilder.send_shop_result(api, 'tok', [_shop('p1'), _shop('p2')], _user())

        mock_quota.assert_not_called()
        mock_detail.assert_not_called()

    def test_quota_exhausted_still_replies_list(self):
        api, mock_get, _, _ = self._send([_shop('p1'), _shop('p2')], get_or_create_return=(QUOTA_EXCEEDED, None))

        mock_get.assert_not_called()
        texts = [getattr(m, 'text', '') or '' for m in api.reply_message.call_args.args[0].messages]
        assert not any('額度已達上限' in t for t in texts)

    def test_db_cafe_takes_priority_over_summary(self):
        CafeFactory(place_id='p1', name='DB店名', last_refreshed=timezone.now())

        _, mock_get, mock_resolve, _ = self._send([_shop('p1'), _shop('p2')])

        mock_get.assert_not_called()
        infos = mock_resolve.call_args.args[0]
        assert infos[0]['name'] == 'DB店名'
        assert not infos[0].get('is_summary')
        assert infos[1] == _summary('p2')

    def test_order_follows_search_result(self):
        CafeFactory(place_id='p2', last_refreshed=timezone.now())

        _, _, mock_resolve, mock_flex = self._send([_shop('p3'), _shop('p2'), _shop('p1')])

        assert [i['place_id'] for i in mock_resolve.call_args.args[0]] == ['p3', 'p2', 'p1']
        assert [c.args[0]['place_id'] for c in mock_flex.call_args_list] == ['p3', 'p2', 'p1']

    def test_summary_card_is_built_with_is_multiple(self):
        _, _, _, mock_flex = self._send([_shop('p1'), _shop('p2')])

        for call in mock_flex.call_args_list:
            assert call.args[0]['is_summary'] is True
            assert call.kwargs['is_multiple'] is True

    def test_without_summary_keeps_existing_detail_flow(self):
        api, mock_get, _, _ = self._send(
            [_shop('p1', with_summary=False), _shop('p2', with_summary=False)],
            get_or_create_return=({'place_id': 'x', 'name': 'X'}, MagicMock()),
        )

        assert mock_get.call_count == 2

    def test_without_summary_quota_exceeded_still_short_circuits(self):
        api, _, _, _ = self._send(
            [_shop('p1', with_summary=False), _shop('p2', with_summary=False)],
            get_or_create_return=(QUOTA_EXCEEDED, None),
        )

        assert '額度已達上限' in api.reply_message.call_args.args[0].messages[0].text

    def test_mixed_with_and_without_summary(self):
        api, mock_get, mock_resolve, _ = self._send(
            [_shop('p1'), _shop('p2', with_summary=False)],
            get_or_create_return=({'place_id': 'p2', 'name': 'Detail店'}, MagicMock()),
        )

        mock_get.assert_called_once_with('p2', 'user1')
        infos = mock_resolve.call_args.args[0]
        assert infos[0] == _summary('p1')
        assert infos[1]['name'] == 'Detail店'

    @pytest.mark.parametrize('summary', [None, {}])
    def test_empty_summary_falls_back_to_detail(self, summary):
        shops = [_shop('p1'), _shop('p2')]
        shops[1]['summary'] = summary

        _, mock_get, _, _ = self._send(shops, get_or_create_return=({'place_id': 'p2'}, MagicMock()))

        mock_get.assert_called_once_with('p2', 'user1')

    def test_single_shop_with_summary_still_fetches_detail(self):
        api = MagicMock()
        fake_cafe = MagicMock()
        user = _user()
        user.favorites.filter.return_value.exists.return_value = False
        with patch(GET_OR_CREATE, return_value=({'place_id': 'p1', 'name': 'Detail'}, fake_cafe)) as mock_get, \
             patch.object(FlexMessageBuilder, 'create_shop_flex_message', return_value={'type': 'bubble'}) as mock_flex:
            LineMessageBuilder.send_shop_result(api, 'tok', [_shop('p1')], user)

        mock_get.assert_called_once_with('p1', 'user1')
        mock_flex.assert_called_once_with({'place_id': 'p1', 'name': 'Detail'})


@pytest.mark.django_db
class TestResolvePhotoUrlsForSummary:

    def _db_info(self, pid):
        return {'place_id': pid, 'photo_reference': f'ref-{pid}', 'photo_s3_url': ''}

    def test_summary_uses_new_photo_api_and_db_uses_get_photo_url(self):
        infos = [_summary('s1'), self._db_info('d1')]

        with patch.object(GoogleAPI, 'resolve_new_photo_uri', return_value='https://new/s1.jpg') as mock_new, \
             patch.object(FlexMessageBuilder, 'get_photo_url', return_value='https://old/d1.jpg') as mock_old, \
             patch('line_bot.builders.message_sender.connections'):
            result = LineMessageBuilder._resolve_photo_urls_concurrently(infos)

        assert result == {'s1': 'https://new/s1.jpg', 'd1': 'https://old/d1.jpg'}
        mock_new.assert_called_once_with('places/s1/photos/ref')
        mock_old.assert_called_once()
        assert mock_old.call_args.args[0]['place_id'] == 'd1'

    def test_summary_photo_none_falls_back_to_default(self):
        with patch.object(GoogleAPI, 'resolve_new_photo_uri', return_value=None), \
             patch('line_bot.builders.message_sender.connections'):
            result = LineMessageBuilder._resolve_photo_urls_concurrently([_summary('s1')])

        assert result == {'s1': FlexMessageBuilder.DEFAULT_PHOTO_URL}

    def test_summary_without_photo_name_passes_empty(self):
        info = _summary('s1')
        info['photo_name'] = ''
        with patch.object(GoogleAPI, 'resolve_new_photo_uri', return_value=None) as mock_new, \
             patch('line_bot.builders.message_sender.connections'):
            result = LineMessageBuilder._resolve_photo_urls_concurrently([info])

        mock_new.assert_called_once_with('')
        assert result == {'s1': FlexMessageBuilder.DEFAULT_PHOTO_URL}

    def test_summary_photo_exception_does_not_affect_others(self):
        def fake_new(name):
            if 's1' in name:
                raise RuntimeError('boom')
            return f'https://new/{name}.jpg'

        with patch.object(GoogleAPI, 'resolve_new_photo_uri', side_effect=fake_new), \
             patch('line_bot.builders.message_sender.connections'):
            result = LineMessageBuilder._resolve_photo_urls_concurrently([_summary('s1'), _summary('s2')])

        assert result['s1'] == FlexMessageBuilder.DEFAULT_PHOTO_URL
        assert result['s2'] == 'https://new/places/s2/photos/ref.jpg'

    def test_summary_does_not_trigger_s3_upload(self):
        with patch.object(GoogleAPI, 'resolve_new_photo_uri', return_value='https://new/s1.jpg'), \
             patch.object(FlexMessageBuilder, '_trigger_s3_upload') as mock_upload, \
             patch('line_bot.builders.message_sender.connections'):
            LineMessageBuilder._resolve_photo_urls_concurrently([_summary('s1')])

        mock_upload.assert_not_called()

    def test_summary_and_db_photos_resolve_concurrently(self):
        barrier = threading.Barrier(2, timeout=1.0)

        def fake_new(name):
            barrier.wait()
            return 'https://new/s1.jpg'

        def fake_old(info, allow_sync_resolve=True):
            barrier.wait()
            return 'https://old/d1.jpg'

        with patch.object(GoogleAPI, 'resolve_new_photo_uri', side_effect=fake_new), \
             patch.object(FlexMessageBuilder, 'get_photo_url', side_effect=fake_old), \
             patch('line_bot.builders.message_sender.connections'):
            result = LineMessageBuilder._resolve_photo_urls_concurrently([_summary('s1'), self._db_info('d1')])

        assert result == {'s1': 'https://new/s1.jpg', 'd1': 'https://old/d1.jpg'}
