# The MIT License (MIT)
#
# Copyright (c) Frederic Guillot
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

import io
import time
import unittest
from unittest import mock

import requests
from requests.adapters import BaseAdapter
from requests.exceptions import Timeout

import miniflux
from miniflux import (
    AccessForbidden,
    AccessUnauthorized,
    BadRequest,
    ClientError,
    ResourceNotFound,
    ServerError,
)

# Options the client passes to session.request() on every call, besides the timeout.
API_KEY_REQUEST_OPTIONS = {
    "headers": {"User-Agent": "Miniflux Python Client Library", "X-Auth-Token": "secret"},
    "auth": None,
    "allow_redirects": False,
}
BASIC_AUTH_REQUEST_OPTIONS = {
    "headers": {"User-Agent": "Miniflux Python Client Library"},
    "auth": ("username", "password"),
    "allow_redirects": False,
}


class TestMinifluxClient(unittest.TestCase):
    def test_get_error_reason(self):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = {"error_message": "some error"}
        error = ResourceNotFound(response)
        self.assertEqual(error.status_code, 404)
        self.assertEqual(error.get_error_reason(), "some error")

    def test_error_str_with_json_reason(self):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = {"error_message": "feed not found"}
        error = ResourceNotFound(response)
        self.assertEqual(str(error), "feed not found")

    def test_error_str_without_json_reason(self):
        response = mock.Mock()
        response.status_code = 500
        response.headers = {}
        error = ServerError(response)
        self.assertEqual(str(error), "status_code=500")

    def test_default_session_not_shared(self):
        client_one = miniflux.Client("http://localhost", api_key="token-one")
        client_two = miniflux.Client("http://localhost", api_key="token-two")

        self.assertIsNot(client_one._session, client_two._session)

    def test_get_error_without_reason(self):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = {}
        error = ResourceNotFound(response)
        self.assertEqual(error.status_code, 404)
        self.assertEqual(error.get_error_reason(), "status_code=404")

    def test_get_error_with_bad_response(self):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = None
        error = ResourceNotFound(response)
        self.assertEqual(error.status_code, 404)
        self.assertEqual(error.get_error_reason(), "status_code=404")

    def test_get_error_reason_with_charset_in_content_type(self):
        response = mock.Mock()
        response.status_code = 400
        response.headers = {"Content-Type": "application/json; charset=utf-8"}
        response.json.return_value = {"error_message": "invalid input"}
        error = BadRequest(response)
        self.assertEqual(error.get_error_reason(), "invalid input")

    def test_get_error_reason_without_json_content_type(self):
        response = mock.Mock()
        response.status_code = 500
        response.headers = {"Content-Type": "text/html"}
        response.json = mock.Mock()

        error = ServerError(response)

        self.assertEqual(error.get_error_reason(), "status_code=500")
        response.json.assert_not_called()

    def test_get_error_reason_without_content_type_header(self):
        response = mock.Mock()
        response.status_code = 403
        response.headers = {}
        response.json = mock.Mock()

        error = AccessForbidden(response)

        self.assertEqual(error.get_error_reason(), "status_code=403")
        response.json.assert_not_called()

    def test_error_response_with_invalid_json_body(self):
        # A reverse proxy can answer with an HTML error page while keeping a JSON content type.
        response = requests.Response()
        response.status_code = 502
        response.headers["Content-Type"] = "application/json"
        response.raw = io.BytesIO(b"<html>Bad Gateway</html>")

        session = requests.Session()
        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)

        with self.assertRaises(ServerError) as context:
            client.get_version()

        self.assertEqual(context.exception.status_code, 502)
        self.assertEqual(str(context.exception), "status_code=502")

    def test_base_url_with_trailing_slash(self):
        session = requests.Session()
        expected_result = [{"url": "http://example.org/feed", "title": "Example", "type": "RSS"}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost/", "username", "password", session=session)
        result = client.discover("http://example.org/")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/discover",
            json={"url": "http://example.org/"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_flush_history(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 202

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.flush_history()

        session.request.assert_called_once_with(
            "DELETE",
            "http://localhost/v1/flush-history",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_get_version(self):
        session = requests.Session()
        expected_result = {
            "version": "dev",
            "commit": "HEAD",
            "build_date": "undefined",
            "go_version": "go1.21.1",
            "compiler": "gc",
            "arch": "amd64",
            "os": "darwin",
        }

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_version()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/version",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_me(self):
        session = requests.Session()
        expected_result = {"id": 123, "username": "foobar"}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.me()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/me",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_me_with_server_error(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 500

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ServerError):
            client.me()

    def test_discover(self):
        session = requests.Session()
        expected_result = [{"url": "http://example.org/feed", "title": "Example", "type": "RSS"}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.discover("http://example.org/")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/discover",
            json={"url": "http://example.org/"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_discover_with_credentials(self):
        session = requests.Session()
        expected_result = [{"url": "http://example.org/feed", "title": "Example", "type": "RSS"}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.discover(
            "http://example.org/",
            username="foobar",
            password="secret",
            user_agent="Bot",
        )

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/discover",
            json={"url": "http://example.org/", "username": "foobar", "password": "secret", "user_agent": "Bot"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_discover_with_server_error(self):
        session = requests.Session()
        expected_result = {"error_message": "some error"}

        response = mock.Mock()
        response.status_code = 500
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ServerError):
            client.discover("http://example.org/")

    def test_export(self):
        session = requests.Session()
        expected_result = "OPML feed"

        response = mock.Mock()
        response.status_code = 200
        response.text = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.export()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/export",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_import(self):
        session = requests.Session()
        input_data = "my opml data"

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = {"message": "Feeds imported successfully"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.import_feeds(input_data)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/import",
            data=input_data,
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, {"message": "Feeds imported successfully"})

    def test_import_failure(self):
        session = requests.Session()
        input_data = "my opml data"

        response = mock.Mock()
        response.status_code = 500
        response.json.return_value = {"error_message": "random error"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ServerError):
            client.import_feeds(input_data)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/import",
            data=input_data,
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

    def test_get_feed(self):
        session = requests.Session()
        expected_result = {"id": 123, "title": "Example"}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_feed(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/123",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_feed_icon(self):
        session = requests.Session()
        expected_result = {
            "id": 11,
            "mime_type": "image/x-icon",
            "data": "image/x-icon;base64,data",
        }

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_icon_by_feed_id(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/123/icon",
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_icon(self):
        session = requests.Session()
        expected_result = {
            "id": 11,
            "mime_type": "image/x-icon",
            "data": "image/x-icon;base64,data",
        }

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_icon(11)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/icons/11",
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_create_feed(self):
        session = requests.Session()
        expected_result = {"feed_id": 42}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_feed("http://example.org/feed", 123)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": 123},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_no_category(self):
        session = requests.Session()
        expected_result = {"feed_id": 42}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_feed("http://example.org/feed")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": None},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_credentials(self):
        session = requests.Session()
        expected_result = {"feed_id": 42}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_feed("http://example.org/feed", 123, username="foobar", password="secret")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={
                "feed_url": "http://example.org/feed",
                "category_id": 123,
                "username": "foobar",
                "password": "secret",
            },
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_crawler_enabled(self):
        session = requests.Session()
        expected_result = {"feed_id": 42}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_feed("http://example.org/feed", 123, crawler=True)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": 123, "crawler": True},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_custom_user_agent_and_crawler_disabled(self):
        session = requests.Session()
        expected_result = {"feed_id": 42}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_feed("http://example.org/feed", 123, crawler=False, user_agent="GoogleBot")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={
                "feed_url": "http://example.org/feed",
                "category_id": 123,
                "crawler": False,
                "user_agent": "GoogleBot",
            },
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_update_feed(self):
        session = requests.Session()
        expected_result = {"id": 123, "crawler": True, "username": "test"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_feed(123, crawler=True, username="test")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/feeds/123",
            json={"crawler": True, "username": "test"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_refresh_all_feeds(self):
        session = requests.Session()
        expected_result = True

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.refresh_all_feeds()

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/feeds/refresh",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_refresh_feed(self):
        session = requests.Session()
        expected_result = True

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.refresh_feed(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/feeds/123/refresh",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_refresh_category(self):
        session = requests.Session()
        expected_result = True

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.refresh_category(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/categories/123/refresh",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_feed_entry(self):
        session = requests.Session()
        expected_result = {}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_feed_entry(123, 456)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/123/entries/456",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_feed_entries(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_feed_entries(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/123/entries",
            params=None,
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_feed_entries_with_direction_param(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_feed_entries(123, direction="asc")

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/123/entries",
            params={"direction": "asc"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_import_entry(self):
        session = requests.Session()
        expected_result = {"id": 1790}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.import_entry(
            123,
            url="http://example.org/article.html",
            title="Entry Title",
            starred=True,
            tags=["tag1", "tag2"],
        )

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds/123/entries/import",
            json={
                "url": "http://example.org/article.html",
                "title": "Entry Title",
                "starred": True,
                "tags": ["tag1", "tag2"],
            },
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_import_entry_with_published_at_timestamp(self):
        session = requests.Session()
        expected_result = {"id": 1790}
        published_at = int(time.time())

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.import_entry(
            123,
            url="http://example.org/article.html",
            published_at=published_at,
        )

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds/123/entries/import",
            json={"url": "http://example.org/article.html", "published_at": published_at},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_import_entry_when_existing(self):
        session = requests.Session()
        expected_result = {"id": 1790}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.import_entry(123, url="http://example.org/article.html")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds/123/entries/import",
            json={"url": "http://example.org/article.html"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_import_entry_without_url(self):
        session = requests.Session()
        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ValueError):
            client.import_entry(123, url="")

    def test_mark_feed_as_read(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        client.mark_feed_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/feeds/123/mark-all-as-read",
            timeout=30,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_mark_category_entries_as_read(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        client.mark_category_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/categories/123/mark-all-as-read",
            timeout=30,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_mark_user_entries_as_read(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        client.mark_user_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/users/123/mark-all-as-read",
            timeout=30,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_get_entry(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entry(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/123",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_fetch_entry_content(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.fetch_entry_content(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/123/fetch-content",
            params=None,
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_fetch_entry_content_with_update_content(self):
        session = requests.Session()
        expected_result = {"content": "<p>Scraped content</p>", "reading_time": 2}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.fetch_entry_content(123, update_content=True)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/123/fetch-content",
            params={"update_content": "true"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entries(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entries(status="unread", limit=10, offset=5)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"status": "unread", "limit": 10, "offset": 5},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entries_with_before_param(self):
        param_value = int(time.time())
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entries(before=param_value)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"before": param_value},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entries_with_starred_param(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entries(starred=True)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"starred": "true"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entries_with_starred_param_at_false(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entries(starred=False, after_entry_id=123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"starred": "false", "after_entry_id": 123},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entries_with_zero_offset(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_entries(offset=0, status="unread")

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"offset": 0, "status": "unread"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_entry_ids(self):
        session = requests.Session()
        expected_result = {"total": 2, "entry_ids": [456, 123]}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_entry_ids()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/ids",
            params=None,
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_entry_ids_with_filters(self):
        session = requests.Session()
        expected_result = {"total": 1, "entry_ids": [123]}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_entry_ids(
            limit=100,
            offset=0,
            status=["read", "unread"],
            starred=False,
            order="published_at",
            direction="asc",
            feed_id=12,
            category_id=34,
            published_after=1736200000,
            changed_before=1736300000,
            after_entry_id=99,
            search="python",
            tags=["news", "tech"],
            globally_visible=True,
        )

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/ids",
            params={
                "limit": 100,
                "offset": 0,
                "status": ["read", "unread"],
                "starred": "false",
                "order": "published_at",
                "direction": "asc",
                "feed_id": 12,
                "category_id": 34,
                "published_after": 1736200000,
                "changed_before": 1736300000,
                "after_entry_id": 99,
                "search": "python",
                "tags": ["news", "tech"],
                "globally_visible": "true",
            },
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_entry_ids_query_string(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {"total": 0, "entry_ids": []}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        client.get_entry_ids(starred=True, status=["read", "unread"], tags=["a", "b"])

        # The endpoint rejects "True" and expects repeated parameters for lists.
        args, kwargs = session.request.call_args
        url = requests.Request("GET", args[1], params=kwargs["params"]).prepare().url
        self.assertEqual(
            url,
            "http://localhost/v1/entries/ids?starred=true&status=read&status=unread&tags=a&tags=b",
        )

    def test_get_entry_ids_with_bad_request(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 400
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = {"error_message": "invalid feed_id parameter, must be a positive integer"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)

        with self.assertRaises(BadRequest) as context:
            client.get_entry_ids(feed_id=-1)

        self.assertEqual(str(context.exception), "invalid feed_id parameter, must be a positive integer")

    def test_get_user_by_id(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_user_by_id(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/users/123",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_inexisting_user(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 404
        response.json.return_value = {"error_message": "some error"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ResourceNotFound):
            client.get_user_by_id(123)

    def test_get_user_by_username(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_user_by_username("foobar")

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/users/foobar",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_update_user(self):
        session = requests.Session()
        expected_result = {"id": 123, "theme": "Black", "language": "fr_FR"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_user(123, theme="black", language="fr_FR")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/users/123",
            json={"theme": "black", "language": "fr_FR"},
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_timeout(self):
        session = requests.Session()
        session.request = mock.Mock()
        session.request.side_effect = Timeout()

        client = miniflux.Client("http://localhost", "username", "password", 1.0, session=session)
        with self.assertRaises(Timeout):
            client.export()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/export",
            timeout=1.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

    def test_api_key_auth(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 200
        response.text = "OPML feed"

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.export()

        self.assertEqual(result, "OPML feed")

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/export",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_share_entry(self):
        session = requests.Session()
        expected_result = {"share_code": "ExampleShareCode"}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result
        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.share_entry(123)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/entries/123/share",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, "ExampleShareCode")

    def test_share_entry_created(self):
        session = requests.Session()
        expected_result = {"share_code": "ExampleShareCode"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result
        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.share_entry(123)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/entries/123/share",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, "ExampleShareCode")

    def test_share_entry_not_found(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 404
        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        with self.assertRaises(ResourceNotFound):
            client.share_entry(123)

    def test_unshare_entry(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.unshare_entry(123)

        session.request.assert_called_once_with(
            "DELETE",
            "http://localhost/v1/entries/123/share",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_unshare_entry_not_found(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 404

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        with self.assertRaises(ResourceNotFound):
            client.unshare_entry(123)

    def test_save_entry(self):
        session = requests.Session()
        expected_result = True

        response = mock.Mock()
        response.status_code = 202
        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.save_entry(123)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/entries/123/save",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_category_entry(self):
        session = requests.Session()
        expected_result = {}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_category_entry(123, 456)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/categories/123/entries/456",
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_category_entries(self):
        session = requests.Session()
        expected_result = []

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_category_entries(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/categories/123/entries",
            params=None,
            timeout=30,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_get_categories(self):
        session = requests.Session()
        expected_result = [{"id": 1, "title": "All", "user_id": 1, "hide_globally": False}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_categories()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/categories",
            params=None,
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_categories_with_counts(self):
        session = requests.Session()
        expected_result = [
            {"id": 1, "title": "All", "user_id": 1, "hide_globally": False, "feed_count": 3, "total_unread": 7}
        ]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_categories(counts=True)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/categories",
            params={"counts": "true"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_create_category(self):
        session = requests.Session()
        expected_result = {"id": 2, "title": "News", "user_id": 1, "hide_globally": False}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_category("News")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/categories",
            json={"title": "News"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_create_category_hidden_globally(self):
        session = requests.Session()
        expected_result = {"id": 2, "title": "News", "user_id": 1, "hide_globally": True}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.create_category("News", hide_globally=True)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/categories",
            json={"title": "News", "hide_globally": True},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_update_category(self):
        session = requests.Session()
        expected_result = {"id": 2, "title": "Tech", "user_id": 1, "hide_globally": False}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_category(2, "Tech")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/categories/2",
            json={"id": 2, "title": "Tech"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_update_category_hide_globally_only(self):
        session = requests.Session()
        expected_result = {"id": 2, "title": "Tech", "user_id": 1, "hide_globally": False}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_category(2, hide_globally=False)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/categories/2",
            json={"id": 2, "hide_globally": False},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_update_entry_title(self):
        session = requests.Session()
        expected_result = {"id": 123, "title": "New title"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_entry(entry_id=123, title="New title")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries/123",
            json={"title": "New title"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_update_entry_content(self):
        session = requests.Session()
        expected_result = {"id": 123, "content": "New content"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_entry(entry_id=123, content="New content")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries/123",
            json={"content": "New content"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_update_entries_status(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_entries(entry_ids=[123, 456], status="read")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123, 456], "status": "read"},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_update_entries_starred(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_entries(entry_ids=[123, 456], starred=False)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123, 456], "starred": False},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_update_entries_status_and_starred(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.update_entries([123], "unread", starred=True)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123], "status": "unread", "starred": True},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_update_entries_without_status_or_starred(self):
        session = requests.Session()
        session.request = mock.Mock()

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ValueError):
            client.update_entries(entry_ids=[123])

        session.request.assert_not_called()

    def test_get_enclosure(self):
        session = requests.Session()
        expected_result = {"id": 123, "mime_type": "audio/mpeg"}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_enclosure(123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/enclosures/123",
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertEqual(result, expected_result)

    def test_update_enclosure(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        self.assertTrue(client.update_enclosure(123, media_progression=42))

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/enclosures/123",
            json={"media_progression": 42},
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

    def test_get_integrations_status(self):
        session = requests.Session()
        expected_result = {"has_integrations": True}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        result = client.get_integrations_status()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/integrations/status",
            timeout=30.0,
            **BASIC_AUTH_REQUEST_OPTIONS,
        )

        self.assertTrue(result)

    def test_get_api_keys(self):
        session = requests.Session()
        expected_result = [{"id": 1, "description": "Test API Key"}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_api_keys()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/api-keys",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_create_api_key(self):
        session = requests.Session()
        expected_result = {"id": 2, "description": "New API Key", "token": "some-token"}

        response = mock.Mock()
        response.status_code = 201
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.create_api_key("New API Key")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/api-keys",
            json={"description": "New API Key"},
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_delete_api_key(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        client.delete_api_key(1)

        session.request.assert_called_once_with(
            "DELETE",
            "http://localhost/v1/api-keys/1",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_not_found_response(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 404
        response.json.return_value = {"error_message": "Not found"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ResourceNotFound):
            client.get_version()

    def test_unauthorized_response(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 401
        response.json.return_value = {"error_message": "Unauthorized"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(AccessUnauthorized):
            client.get_version()

    def test_forbidden_response(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 403
        response.json.return_value = {"error_message": "Forbidden"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(AccessForbidden):
            client.get_version()

    def test_bad_request_response(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 400
        response.json.return_value = {"error_message": "Bad request"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(BadRequest):
            client.get_version()

    def test_server_error_response(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 500
        response.json.return_value = {"error_message": "Server error"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)

        with self.assertRaises(ServerError):
            client.get_version()

    def test_session_closed(self):
        session = mock.Mock()

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        client.close()

        session.close.assert_called()

    def test_context_manager_exit_on_error(self):
        response = mock.Mock()
        response.status_code = 500
        response.json.return_value = {"error_message": "Server error"}

        session = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", session=session)
        with client, self.assertRaises(ServerError):
            client.get_version()

        session.close.assert_called()

    def test_context_manager_returns_client_and_closes_session(self):
        session = mock.Mock()

        with miniflux.Client("http://localhost", api_key="secret", session=session) as client:
            self.assertIsInstance(client, miniflux.Client)
            session.close.assert_not_called()

        session.close.assert_called_once()

    def test_invalid_base_url_is_rejected(self):
        for base_url in ("localhost", "ftp://localhost", "//localhost", ""):
            with self.subTest(base_url=base_url), self.assertRaises(ValueError):
                miniflux.Client(base_url, api_key="secret")

    def test_missing_credentials_are_rejected(self):
        for credentials in (
            {},
            {"username": "username"},
            {"password": "password"},
            {"username": "username", "password": ""},
            {"api_key": ""},
        ):
            with self.subTest(credentials=credentials), self.assertRaises(ValueError):
                miniflux.Client("http://localhost", **credentials)

    def test_api_key_takes_precedence_over_basic_auth(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {"id": 123, "username": "foobar"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", "username", "password", api_key="secret", session=session)
        client.me()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/me",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_unmapped_error_status_raises_client_error(self):
        for status_code in (405, 409, 422, 429):
            with self.subTest(status_code=status_code):
                session = requests.Session()

                response = mock.Mock()
                response.status_code = status_code
                response.headers = {}

                session.request = mock.Mock()
                session.request.return_value = response

                client = miniflux.Client("http://localhost", api_key="secret", session=session)

                with self.assertRaises(ClientError) as context:
                    client.get_version()

                self.assertIs(type(context.exception), ClientError)
                self.assertEqual(context.exception.status_code, status_code)

    def test_any_5xx_status_raises_server_error(self):
        for status_code in (502, 503, 504):
            with self.subTest(status_code=status_code):
                session = requests.Session()

                response = mock.Mock()
                response.status_code = status_code
                response.headers = {}

                session.request = mock.Mock()
                session.request.return_value = response

                client = miniflux.Client("http://localhost", api_key="secret", session=session)

                with self.assertRaises(ServerError) as context:
                    client.get_version()

                self.assertEqual(context.exception.status_code, status_code)

    def test_delete_with_unexpected_success_status_raises(self):
        # Deletions answer 204: a 200 means the request did not reach Miniflux, for example a login page.
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 200
        response.headers = {"Content-Type": "text/html"}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)

        with self.assertRaises(ClientError) as context:
            client.delete_feed(123)

        self.assertEqual(context.exception.status_code, 200)

    def test_share_entry_without_share_code(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 200
        response.headers = {"Content-Type": "application/json"}
        response.json.return_value = {}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)

        with self.assertRaises(ClientError) as context:
            client.share_entry(123)

        self.assertEqual(context.exception.status_code, 200)

    def test_get_feeds(self):
        session = requests.Session()
        expected_result = [{"id": 123, "title": "Example"}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_feeds()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_get_category_feeds(self):
        session = requests.Session()
        expected_result = [{"id": 123, "title": "Example", "category": {"id": 7}}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_category_feeds(7)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/categories/7/feeds",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_delete_feed(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.delete_feed(123)

        session.request.assert_called_once_with(
            "DELETE",
            "http://localhost/v1/feeds/123",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertIsNone(result)

    def test_delete_category(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.delete_category(7)

        session.request.assert_called_once_with(
            "DELETE",
            "http://localhost/v1/categories/7",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertIsNone(result)

    def test_get_users(self):
        session = requests.Session()
        expected_result = [{"id": 1, "username": "admin", "is_admin": True}]

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_users()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/users",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_create_user(self):
        for kwargs, is_admin in (({}, False), ({"is_admin": True}, True)):
            with self.subTest(is_admin=is_admin):
                session = requests.Session()
                expected_result = {"id": 2, "username": "foobar", "is_admin": is_admin}

                response = mock.Mock()
                response.status_code = 201
                response.json.return_value = expected_result

                session.request = mock.Mock()
                session.request.return_value = response

                client = miniflux.Client("http://localhost", api_key="secret", session=session)
                result = client.create_user("foobar", "secret-password", **kwargs)

                session.request.assert_called_once_with(
                    "POST",
                    "http://localhost/v1/users",
                    json={"username": "foobar", "password": "secret-password", "is_admin": is_admin},
                    timeout=30.0,
                    **API_KEY_REQUEST_OPTIONS,
                )
                self.assertEqual(result, expected_result)

    def test_get_feed_counters(self):
        session = requests.Session()
        expected_result = {"reads": {"123": 4}, "unreads": {"123": 2}}

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = expected_result

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.get_feed_counters()

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/feeds/counters",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, expected_result)

    def test_toggle_bookmark(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 204

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)
        result = client.toggle_bookmark(123)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries/123/bookmark",
            timeout=30.0,
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertTrue(result)

    def test_toggle_bookmark_not_found(self):
        session = requests.Session()

        response = mock.Mock()
        response.status_code = 404
        response.headers = {}

        session.request = mock.Mock()
        session.request.return_value = response

        client = miniflux.Client("http://localhost", api_key="secret", session=session)

        with self.assertRaises(ResourceNotFound):
            client.toggle_bookmark(123)


class RecordingAdapter(BaseAdapter):
    """
    Transport adapter that records every request it is given and answers it without network access.

    It runs underneath the real requests machinery, so redirects, authentication and URL
    normalization behave exactly as they would against a real server.
    """

    def __init__(self, respond=None):
        super().__init__()
        self.requests = []
        self._respond = respond or (lambda request: (200, {"Content-Type": "application/json"}, b"{}"))

    def send(self, request, **kwargs):
        self.requests.append(request)
        status_code, headers, body = self._respond(request)
        response = requests.Response()
        response.status_code = status_code
        response.headers.update(headers)
        response.raw = io.BytesIO(body)
        response.url = request.url
        response.request = request
        return response

    def close(self):
        pass


class TestRequestSafety(unittest.TestCase):
    BASE_URL = "http://miniflux.example.org"

    def _session(self, adapter):
        session = requests.Session()
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session

    def _redirect_to_attacker(self, request):
        if request.url.startswith(self.BASE_URL):
            return 302, {"Location": "http://attacker.example.net/collect"}, b""
        return 200, {"Content-Type": "application/json"}, b"{}"

    def test_redirect_to_another_host_is_not_followed(self):
        adapter = RecordingAdapter(self._redirect_to_attacker)
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))

        with self.assertRaises(miniflux.UnexpectedRedirect):
            client.me()

        self.assertEqual([r.url for r in adapter.requests], ["http://miniflux.example.org/v1/me"])

    def test_redirect_raises_error_naming_the_target(self):
        # refresh_all_feeds() treats any status below 400 as success, so a redirect must not slip through.
        adapter = RecordingAdapter(self._redirect_to_attacker)
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))

        with self.assertRaises(miniflux.UnexpectedRedirect) as ctx:
            client.refresh_all_feeds()

        self.assertEqual(ctx.exception.status_code, 302)
        self.assertIn("http://attacker.example.net/collect", str(ctx.exception))

    def test_credentials_are_not_added_to_caller_session(self):
        for credentials in ({"api_key": "secret"}, {"username": "username", "password": "password"}):
            with self.subTest(credentials=list(credentials)):
                adapter = RecordingAdapter()
                session = self._session(adapter)
                miniflux.Client(self.BASE_URL, session=session, **credentials)

                session.get("http://other.example.net/")

                self.assertNotIn("X-Auth-Token", adapter.requests[0].headers)
                self.assertNotIn("Authorization", adapter.requests[0].headers)

    def test_api_key_is_sent_with_requests(self):
        adapter = RecordingAdapter()
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))

        client.me()

        self.assertEqual(adapter.requests[0].headers["X-Auth-Token"], "secret")
        self.assertNotIn("Authorization", adapter.requests[0].headers)

    def test_basic_auth_is_sent_with_requests(self):
        adapter = RecordingAdapter()
        client = miniflux.Client(self.BASE_URL, "username", "password", session=self._session(adapter))

        client.me()

        # base64("username:password")
        self.assertEqual(adapter.requests[0].headers["Authorization"], "Basic dXNlcm5hbWU6cGFzc3dvcmQ=")
        self.assertNotIn("X-Auth-Token", adapter.requests[0].headers)

    def test_user_agent_is_sent_with_requests(self):
        for kwargs, expected in (({}, "Miniflux Python Client Library"), ({"user_agent": "my-app/1.0"}, "my-app/1.0")):
            with self.subTest(expected=expected):
                adapter = RecordingAdapter()
                client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter), **kwargs)

                client.me()

                self.assertEqual(adapter.requests[0].headers["User-Agent"], expected)

    def test_path_parameters_are_encoded(self):
        adapter = RecordingAdapter(
            lambda request: (204 if request.method == "DELETE" else 200, {"Content-Type": "application/json"}, b"{}")
        )
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))
        cases = [
            (lambda: client.get_user_by_username("../api-keys"), "GET", "/v1/users/..%2Fapi-keys"),
            (lambda: client.get_user_by_username("x?admin=1"), "GET", "/v1/users/x%3Fadmin%3D1"),
            (lambda: client.get_user_by_username("x#frag"), "GET", "/v1/users/x%23frag"),
            (lambda: client.delete_user("../feeds/7"), "DELETE", "/v1/users/..%2Ffeeds%2F7"),
            (lambda: client.get_feed_entry(1, "../../../users"), "GET", "/v1/feeds/1/entries/..%2F..%2F..%2Fusers"),
        ]
        for call, method, path in cases:
            with self.subTest(path=path):
                adapter.requests.clear()

                call()

                self.assertEqual([(r.method, r.path_url) for r in adapter.requests], [(method, path)])

    def test_dot_and_empty_path_parameters_are_rejected(self):
        adapter = RecordingAdapter()
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))
        for value in ("..", ".", ""):
            for call in (client.get_user_by_username, client.get_feed):
                with self.subTest(value=value, method=call.__name__), self.assertRaises(ValueError):
                    call(value)

        self.assertEqual(adapter.requests, [])
