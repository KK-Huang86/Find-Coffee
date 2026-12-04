"""Places API (New) searchNearby 與新版照片 media endpoint（lazy-detail-nearby-new-api）"""
import json
import logging

import pytest
from unittest.mock import MagicMock
from requests.exceptions import RequestException, Timeout

from integrations.google.api import GoogleAPI, OutOfServiceAreaError

FAKE_KEY = 'FAKE_TEST_KEY_123'


@pytest.fixture(autouse=True)
def fake_api_key(mocker):
    mocker.patch.object(GoogleAPI, 'GOOGLE_API_KEY', FAKE_KEY)


@pytest.fixture
def use_new(monkeypatch):
    monkeypatch.setenv('NEARBY_API_VERSION', 'new')


@pytest.fixture
def capture_ttl(mocker):
    """TTL 不加隨機偏移，並記錄寫入快取時的 timeout"""
    mocker.patch('utils.cache_guard.random.uniform', return_value=1.0)
    from django.core.cache import cache
    return mocker.patch('utils.cache_guard.cache.set', wraps=cache.set)


def _http(status_code=200, payload=None, json_error=False):
    response = MagicMock()
    response.status_code = status_code
    if json_error:
        response.json.side_effect = json.JSONDecodeError('bad', 'doc', 0)
    else:
        response.json.return_value = payload if payload is not None else {}
    return response


def _place(pid='p1', name='咖啡一號', rating=4.5, count=100, **extra):
    place = {
        'id': pid,
        'displayName': {'text': name, 'languageCode': 'zh-TW'},
        'formattedAddress': '10085台灣台北市中正區晉江街10號',
        'rating': rating,
        'userRatingCount': count,
        'regularOpeningHours': {'weekdayDescriptions': [
            '星期一: 09:00 – 18:00', '星期二: 09:00 – 18:00', '星期三: 09:00 – 18:00',
            '星期四: 09:00 – 18:00', '星期五: 09:00 – 18:00', '星期六: 10:00 – 20:00', '星期日: 休息',
        ]},
        'photos': [{'name': f'places/{pid}/photos/ref_a'}, {'name': f'places/{pid}/photos/ref_b'}],
        'googleMapsUri': f'https://maps.google.com/?cid={pid}',
    }
    place.update(extra)
    return place


def _ok(*places):
    return _http(200, {'places': list(places)})


class TestFetchNearbyNewRequest:

    def test_request_shape(self, mocker):
        mock_post = mocker.patch('integrations.google.api.requests.post', return_value=_ok(_place()))

        GoogleAPI._fetch_nearby_new(25.04, 121.55)

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        url = args[0] if args else kwargs['url']
        assert url == f'{GoogleAPI.PLACES_NEW_BASE_URL}/v1/places:searchNearby'
        headers = kwargs['headers']
        assert headers['X-Goog-Api-Key'] == FAKE_KEY
        assert headers['X-Goog-FieldMask'] == (
            'places.id,places.displayName,places.formattedAddress,places.rating,'
            'places.userRatingCount,places.regularOpeningHours.weekdayDescriptions,'
            'places.photos,places.googleMapsUri'
        )
        body = kwargs['json']
        assert body['includedTypes'] == ['cafe', 'coffee_shop']
        assert body['maxResultCount'] == 20
        assert body['languageCode'] == 'zh-TW'
        assert body['regionCode'] == 'TW'
        circle = body['locationRestriction']['circle']
        assert circle['center'] == {'latitude': 25.04, 'longitude': 121.55}
        assert circle['radius'] == 100
        assert kwargs['timeout'] == 5

    def test_api_key_not_in_url(self, mocker):
        mock_post = mocker.patch('integrations.google.api.requests.post', return_value=_ok(_place()))

        GoogleAPI._fetch_nearby_new(25.04, 121.55)

        args, kwargs = mock_post.call_args
        url = args[0] if args else kwargs['url']
        assert FAKE_KEY not in url
        assert 'params' not in kwargs or FAKE_KEY not in str(kwargs['params'])

    def test_default_base_url(self):
        assert GoogleAPI.PLACES_NEW_BASE_URL == 'https://places.googleapis.com'


class TestFetchNearbyNewTransform:

    def test_summary_fields(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(_place()))

        shops, cacheable = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert cacheable is True
        assert len(shops) == 1
        shop = shops[0]
        assert shop['place_id'] == 'p1'
        assert shop['name'] == '咖啡一號'
        assert shop['rating'] == 4.5
        assert 'weighted_rating' in shop
        assert shop['summary'] == {
            'place_id': 'p1',
            'name': '咖啡一號',
            'address': '台北市中正區晉江街10號',
            'rating': 4.5,
            'user_ratings_total': 100,
            'opening_hours': [
                '星期一: 09:00 – 18:00', '星期二: 09:00 – 18:00', '星期三: 09:00 – 18:00',
                '星期四: 09:00 – 18:00', '星期五: 09:00 – 18:00', '星期六: 10:00 – 20:00', '星期日: 休息',
            ],
            'google_maps': 'https://maps.google.com/?cid=p1',
            'photo_name': 'places/p1/photos/ref_a',
            'is_summary': True,
        }

    def test_place_without_id_is_skipped(self, mocker):
        no_id = _place()
        del no_id['id']
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(no_id, _place(pid='p2')))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert [s['place_id'] for s in shops] == ['p2']

    def test_place_with_empty_id_is_skipped(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(_place(pid=''), _place(pid='p2')))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert [s['place_id'] for s in shops] == ['p2']

    def test_missing_optional_fields(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok({'id': 'bare'}))

        shops, cacheable = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert cacheable is True
        summary = shops[0]['summary']
        assert summary['name'] is None
        assert summary['address'] == ''
        assert summary['rating'] is None
        assert summary['user_ratings_total'] == 0
        assert summary['opening_hours'] == []
        assert summary['google_maps'] == ''
        assert summary['photo_name'] == ''
        assert summary['is_summary'] is True
        assert shops[0]['name'] is None

    def test_empty_photos_list(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(_place(photos=[])))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert shops[0]['summary']['photo_name'] == ''

    def test_opening_hours_without_weekday_descriptions(self, mocker):
        mocker.patch(
            'integrations.google.api.requests.post',
            return_value=_ok(_place(regularOpeningHours={'openNow': True})),
        )

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert shops[0]['summary']['opening_hours'] == []


class TestFetchNearbyNewSorting:

    def test_weighted_rating_sort(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(
            _place(pid='few', rating=5.0, count=3),
            _place(pid='many', rating=4.7, count=800),
            _place(pid='low', rating=3.5, count=30),
        ))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert [s['place_id'] for s in shops] == ['many', 'few', 'low']

    def test_same_rules_as_legacy(self):
        assert GoogleAPI._weighted_rating(4.0, 0) == 4.0
        assert GoogleAPI._weighted_rating(5.0, 50) == pytest.approx((50 * 4.0 + 5.0 * 50) / 100)
        assert GoogleAPI._weighted_rating(None, 0) == 4.0

    def test_no_rating_uses_average(self, mocker):
        no_rating = _place(pid='none')
        del no_rating['rating']
        del no_rating['userRatingCount']
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(no_rating))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert shops[0]['weighted_rating'] == 4.0

    def test_max_ten_results(self, mocker):
        places = [_place(pid=f'p{i:02d}', rating=3.0 + i * 0.1, count=100) for i in range(15)]
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(*places))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert len(shops) == 10
        assert shops[0]['place_id'] == 'p14'

    def test_ties_keep_response_order(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_ok(
            _place(pid='a', rating=4.5, count=100),
            _place(pid='b', rating=4.5, count=100),
            _place(pid='c', rating=4.5, count=100),
        ))

        shops, _ = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert [s['place_id'] for s in shops] == ['a', 'b', 'c']


class TestFetchNearbyNewErrors:

    @pytest.mark.parametrize('payload', [{}, {'places': []}])
    def test_no_places_is_cacheable_empty(self, mocker, payload):
        mocker.patch('integrations.google.api.requests.post', return_value=_http(200, payload))

        assert GoogleAPI._fetch_nearby_new(25.04, 121.55) == ([], True)

    @pytest.mark.parametrize('status', [429, 403])
    def test_quota_or_denied_logs_error(self, mocker, caplog, status):
        mocker.patch('integrations.google.api.requests.post', return_value=_http(
            status, {'error': {'code': status, 'status': 'RESOURCE_EXHAUSTED', 'message': 'nope'}},
        ))

        with caplog.at_level(logging.ERROR, logger='integrations.google.api'):
            result = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert result == ([], False)
        assert any(r.levelno == logging.ERROR and str(status) in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize('status', [400, 500, 503])
    def test_other_http_errors_log_warning(self, mocker, caplog, status):
        mocker.patch('integrations.google.api.requests.post', return_value=_http(status, {}))

        with caplog.at_level(logging.WARNING, logger='integrations.google.api'):
            result = GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert result == ([], False)
        assert any(str(status) in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize('error', [Timeout, RequestException('boom')])
    def test_network_errors(self, mocker, error):
        mocker.patch('integrations.google.api.requests.post', side_effect=error)

        assert GoogleAPI._fetch_nearby_new(25.04, 121.55) == ([], False)

    def test_invalid_json(self, mocker):
        mocker.patch('integrations.google.api.requests.post', return_value=_http(200, json_error=True))

        assert GoogleAPI._fetch_nearby_new(25.04, 121.55) == ([], False)

    @pytest.mark.parametrize('response', [
        _http(429, {'error': {'message': 'quota'}}),
        _http(403, {'error': {'message': 'denied'}}),
        _http(500, {}),
        _http(200, json_error=True),
    ])
    def test_logs_never_contain_api_key(self, mocker, caplog, response):
        mocker.patch('integrations.google.api.requests.post', return_value=response)

        with caplog.at_level(logging.DEBUG):
            GoogleAPI._fetch_nearby_new(25.04, 121.55)

        assert FAKE_KEY not in caplog.text


class TestNearbyVersionSwitch:

    def _patch_both(self, mocker):
        legacy = mocker.patch.object(GoogleAPI, '_fetch_nearby', return_value=([{'place_id': 'legacy'}], True))
        new = mocker.patch.object(GoogleAPI, '_fetch_nearby_new', return_value=([{'place_id': 'new'}], True))
        return legacy, new

    def test_unset_uses_legacy(self, mocker, monkeypatch):
        monkeypatch.delenv('NEARBY_API_VERSION', raising=False)
        mocker.patch('integrations.google.api.config', side_effect=lambda key, default=None, **kw: default)
        legacy, new = self._patch_both(mocker)

        assert GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55) == [{'place_id': 'legacy'}]
        new.assert_not_called()

    def test_legacy_value(self, mocker, monkeypatch):
        monkeypatch.setenv('NEARBY_API_VERSION', 'legacy')
        legacy, new = self._patch_both(mocker)

        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)

        legacy.assert_called_once()
        new.assert_not_called()

    @pytest.mark.parametrize('value', ['new', 'NEW', ' new ', 'New'])
    def test_new_value(self, mocker, monkeypatch, value):
        monkeypatch.setenv('NEARBY_API_VERSION', value)
        legacy, new = self._patch_both(mocker)

        assert GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55) == [{'place_id': 'new'}]
        legacy.assert_not_called()

    @pytest.mark.parametrize('value', ['v2', '', 'true'])
    def test_invalid_value_warns_and_uses_legacy(self, mocker, monkeypatch, caplog, value):
        monkeypatch.setenv('NEARBY_API_VERSION', value)
        legacy, new = self._patch_both(mocker)

        with caplog.at_level(logging.WARNING, logger='integrations.google.api'):
            GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)

        legacy.assert_called_once()
        new.assert_not_called()
        if value:
            assert any('NEARBY_API_VERSION' in r.getMessage() for r in caplog.records)

    def test_new_does_not_read_legacy_cache(self, mocker, monkeypatch):
        legacy, new = self._patch_both(mocker)

        monkeypatch.setenv('NEARBY_API_VERSION', 'legacy')
        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)
        monkeypatch.setenv('NEARBY_API_VERSION', 'new')
        result = GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)

        assert result == [{'place_id': 'new'}]
        new.assert_called_once()

    def test_new_is_cached(self, mocker, use_new):
        legacy, new = self._patch_both(mocker)

        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)
        GoogleAPI.search_nearby_coffee_shops(lat=25.04001, lng=121.55001)

        new.assert_called_once()

    def test_new_empty_result_uses_short_ttl(self, mocker, use_new, capture_ttl):
        mocker.patch('integrations.google.api.requests.post', return_value=_http(200, {'places': []}))

        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)

        assert capture_ttl.call_args.kwargs['timeout'] == GoogleAPI.EMPTY_RESULT_CACHE_TTL

    def test_new_error_not_cached(self, mocker, use_new):
        mock_post = mocker.patch('integrations.google.api.requests.post', return_value=_http(429, {}))

        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)
        GoogleAPI.search_nearby_coffee_shops(lat=25.04, lng=121.55)

        assert mock_post.call_count == 2

    def test_new_out_of_service_area_raises(self, mocker, use_new):
        legacy, new = self._patch_both(mocker)

        with pytest.raises(OutOfServiceAreaError):
            GoogleAPI.search_nearby_coffee_shops(lat=24.15, lng=120.67)
        new.assert_not_called()

    def test_new_geocode_fails_returns_empty(self, mocker, use_new):
        mocker.patch.object(GoogleAPI, '_geocode_address', return_value={})
        legacy, new = self._patch_both(mocker)

        assert GoogleAPI.search_nearby_coffee_shops(address='不存在') == []
        new.assert_not_called()

    def test_new_with_address(self, mocker, use_new):
        mocker.patch.object(GoogleAPI, '_geocode_address', return_value={'lat': 25.04, 'lng': 121.55})
        legacy, new = self._patch_both(mocker)

        GoogleAPI.search_nearby_coffee_shops(address='台北市中正區')

        new.assert_called_once_with(25.04, 121.55)


class TestResolveNewPhotoUri:
    """失敗一律回傳 None，由呼叫端（line_bot）決定預設圖，integrations 不依賴 line_bot"""

    DEFAULT = None

    def test_success(self, mocker):
        mock_get = mocker.patch(
            'integrations.google.api.requests.get',
            return_value=_http(200, {'name': 'x', 'photoUri': 'https://lh3.googleusercontent.com/abc'}),
        )

        result = GoogleAPI.resolve_new_photo_uri('places/p1/photos/ref_a')

        assert result == 'https://lh3.googleusercontent.com/abc'
        args, kwargs = mock_get.call_args
        url = args[0] if args else kwargs['url']
        assert url == f'{GoogleAPI.PLACES_NEW_BASE_URL}/v1/places/p1/photos/ref_a/media'
        assert kwargs['params'] == {'maxWidthPx': 400, 'skipHttpRedirect': 'true'}
        assert kwargs['headers']['X-Goog-Api-Key'] == FAKE_KEY
        assert FAKE_KEY not in url
        assert kwargs['timeout'] == (2, 4)

    @pytest.mark.parametrize('photo_name', ['', None])
    def test_empty_name_skips_request(self, mocker, photo_name):
        mock_get = mocker.patch('integrations.google.api.requests.get')

        assert GoogleAPI.resolve_new_photo_uri(photo_name) == self.DEFAULT
        mock_get.assert_not_called()

    @pytest.mark.parametrize('response', [
        _http(403, {}),
        _http(404, {}),
        _http(500, {}),
        _http(200, {'name': 'x'}),
        _http(200, {'photoUri': ''}),
        _http(200, json_error=True),
    ])
    def test_failures_return_default(self, mocker, caplog, response):
        mocker.patch('integrations.google.api.requests.get', return_value=response)

        with caplog.at_level(logging.DEBUG):
            assert GoogleAPI.resolve_new_photo_uri('places/p1/photos/ref_a') == self.DEFAULT
        assert FAKE_KEY not in caplog.text

    @pytest.mark.parametrize('error', [Timeout, RequestException('boom')])
    def test_network_errors_return_default(self, mocker, error):
        mocker.patch('integrations.google.api.requests.get', side_effect=error)

        assert GoogleAPI.resolve_new_photo_uri('places/p1/photos/ref_a') == self.DEFAULT
