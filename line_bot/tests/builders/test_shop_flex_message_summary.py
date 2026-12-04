"""簡易卡片與台灣時區當天營業時間（lazy-detail-nearby-new-api）"""
from datetime import datetime, timezone as dt_timezone

import pytest
from unittest.mock import patch

from line_bot.builders.shop_flex_message import FlexMessageBuilder

NOW = 'line_bot.builders.shop_flex_message.timezone.now'

WEEK = [
    '星期一: 01:00 – 11:00', '星期二: 02:00 – 12:00', '星期三: 03:00 – 13:00',
    '星期四: 04:00 – 14:00', '星期五: 05:00 – 15:00', '星期六: 06:00 – 16:00', '星期日: 休息',
]


def _utc(*args):
    return datetime(*args, tzinfo=dt_timezone.utc)


class TestFormatOpeningHoursTaipei:

    @pytest.mark.parametrize('utc_now, expected', [
        # 2026-11-30 為星期一
        (_utc(2026, 11, 30, 17, 0), '02:00 – 12:00'),   # 台灣 12/01 01:00 星期二
        (_utc(2026, 11, 29, 16, 0), '01:00 – 11:00'),   # 台灣 11/30 00:00 星期一（UTC 仍是星期日）
        (_utc(2026, 11, 29, 15, 59), '今日休息'),        # 台灣 11/29 23:59 星期日
        (_utc(2026, 11, 30, 3, 0), '01:00 – 11:00'),    # 台灣 11/30 11:00 星期一
        (_utc(2026, 12, 5, 15, 59), '06:00 – 16:00'),   # 台灣 12/05 23:59 星期六
    ])
    def test_today_uses_taipei_time(self, utc_now, expected):
        with patch(NOW, return_value=utc_now):
            assert FlexMessageBuilder.format_opening_hours(WEEK) == expected

    def test_dict_input_uses_taipei_time(self):
        with patch(NOW, return_value=_utc(2026, 11, 30, 17, 0)):  # 台灣星期二
            assert FlexMessageBuilder.format_opening_hours({'星期一': 'A', '星期二': 'B'}) == 'B'

    def test_missing_today(self):
        with patch(NOW, return_value=_utc(2026, 11, 30, 17, 0)):  # 台灣星期二
            assert FlexMessageBuilder.format_opening_hours(['星期一: 09:00 – 18:00']) == '今日未營業'

    @pytest.mark.parametrize('value', [None, [], {}])
    def test_empty(self, value):
        assert FlexMessageBuilder.format_opening_hours(value) == '營業時間未提供'


def _body_texts(bubble):
    texts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get('type') == 'text':
                texts.append(node.get('text'))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(bubble['body'])
    return texts


def _summary(**overrides):
    info = {
        'place_id': 'p1',
        'name': '摘要咖啡',
        'address': '台北市中正區晉江街10號',
        'rating': 4.5,
        'user_ratings_total': 100,
        'opening_hours': WEEK,
        'google_maps': 'https://maps.google.com/?cid=p1',
        'photo_name': 'places/p1/photos/ref',
        'is_summary': True,
    }
    info.update(overrides)
    return info


class TestSummaryCard:

    def _build(self, info):
        with patch(NOW, return_value=_utc(2026, 11, 30, 17, 0)):  # 台灣星期二
            return FlexMessageBuilder.create_shop_flex_message(
                info, is_multiple=True, photo_url_override='https://img/p1.jpg',
            )

    def test_hides_phone_row(self):
        texts = _body_texts(self._build(_summary()))

        assert '📞 電話' not in texts
        assert '電話未提供' not in texts

    def test_shows_core_fields(self):
        bubble = self._build(_summary())
        texts = _body_texts(bubble)

        assert '摘要咖啡' in texts
        assert '台北市中正區晉江街10號' in texts
        assert '02:00 – 12:00' in texts
        assert any('(100則評論)' in (t or '') for t in texts)
        assert bubble['hero']['url'] == 'https://img/p1.jpg'

    def test_footer_buttons(self):
        footer = self._build(_summary())['footer']['contents']

        labels = [b['action']['label'].strip() for b in footer]
        assert labels == ['看地圖', '選擇這間']
        assert footer[0]['action']['uri'] == 'https://maps.google.com/?cid=p1'
        assert footer[1]['action']['data'] == 'action=view_detail&place_id=p1'

    def test_no_attribute_tags_or_ai_summary(self):
        texts = _body_texts(self._build(_summary()))

        assert '🤖 評論摘要' not in texts

    def test_missing_opening_hours(self):
        texts = _body_texts(self._build(_summary(opening_hours=[])))

        assert '營業時間未提供' in texts

    def test_closed_today(self):
        with patch(NOW, return_value=_utc(2026, 11, 29, 3, 0)):  # 台灣星期日
            bubble = FlexMessageBuilder.create_shop_flex_message(
                _summary(), is_multiple=True, photo_url_override='https://img/p1.jpg',
            )

        assert '今日休息' in _body_texts(bubble)

    def test_non_summary_still_shows_phone_placeholder(self):
        info = _summary(is_summary=False)
        texts = _body_texts(self._build(info))

        assert '📞 電話' in texts
        assert '電話未提供' in texts

    def test_info_without_is_summary_key_shows_phone(self):
        info = _summary(phone='02-1234-5678')
        del info['is_summary']
        texts = _body_texts(self._build(info))

        assert '02-1234-5678' in texts
