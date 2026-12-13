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
import json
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
    UnexpectedRedirect,
)

# Options the client passes to session.request() on every call.
API_KEY_REQUEST_OPTIONS = {
    "headers": {"User-Agent": "Miniflux Python Client Library", "X-Auth-Token": "secret"},
    "auth": None,
    "timeout": 30.0,
    "allow_redirects": False,
}
BASIC_AUTH_REQUEST_OPTIONS = {
    "headers": {"User-Agent": "Miniflux Python Client Library"},
    "auth": ("username", "password"),
    "timeout": 30.0,
    "allow_redirects": False,
}
JSON_CONTENT_TYPE = {"Content-Type": "application/json"}

# Only lends its request() signature to the mocked sessions: autospeccing the whole class is slow.
_SESSION_TEMPLATE = requests.Session()


def make_response(status_code, body=None, headers=None):
    """
    Builds a real requests.Response, so the client reads it exactly as it would read a server answer.

    A dict, list or bool body is sent as JSON, with a JSON content type. A str body is sent as is.
    """
    response = requests.Response()
    response.status_code = status_code
    if body is not None and not isinstance(body, str):
        response.headers.update(JSON_CONTENT_TYPE)
        body = json.dumps(body)
    response.headers.update(headers or {})
    response.raw = io.BytesIO((body or "").encode())
    response.encoding = "utf-8"
    return response


def make_client(response=None, base_url="http://localhost", **kwargs):
    """
    Returns a client and its mocked session, which answers every request with `response`.

    session.request() has the signature of requests.Session.request(), so an unknown argument fails the call.
    The client authenticates with the API key "secret" unless other credentials are given.
    """
    session = mock.NonCallableMock(spec=requests.Session)
    session.request = mock.create_autospec(_SESSION_TEMPLATE.request, return_value=response)
    if not kwargs.keys() & {"api_key", "username", "password"}:
        kwargs["api_key"] = "secret"
    return miniflux.Client(base_url, session=session, **kwargs), session


class TestErrorHandling(unittest.TestCase):
    def test_error_status_mapping(self):
        cases = [
            (400, BadRequest),
            (401, AccessUnauthorized),
            (403, AccessForbidden),
            (404, ResourceNotFound),
            (405, ClientError),
            (409, ClientError),
            (422, ClientError),
            (429, ClientError),
            (500, ServerError),
            (502, ServerError),
            (503, ServerError),
            (504, ServerError),
        ]
        for status_code, error_class in cases:
            with self.subTest(status_code=status_code):
                client, _ = make_client(make_response(status_code))

                with self.assertRaises(ClientError) as context:
                    client.get_version()

                self.assertIs(type(context.exception), error_class)
                self.assertEqual(context.exception.status_code, status_code)

    def test_error_message(self):
        cases = [
            ("JSON error message", 404, '{"error_message": "feed not found"}', JSON_CONTENT_TYPE, "feed not found"),
            (
                "charset in content type",
                400,
                '{"error_message": "invalid input"}',
                {"Content-Type": "application/json; charset=utf-8"},
                "invalid input",
            ),
            ("JSON without error message", 404, "{}", JSON_CONTENT_TYPE, "status_code=404"),
            ("JSON null", 404, "null", JSON_CONTENT_TYPE, "status_code=404"),
            ("JSON list", 400, '["invalid input"]', JSON_CONTENT_TYPE, "status_code=400"),
            # A reverse proxy can answer with an HTML error page while keeping a JSON content type.
            ("invalid JSON", 502, "<html>Bad Gateway</html>", JSON_CONTENT_TYPE, "status_code=502"),
            ("empty JSON body", 500, "", JSON_CONTENT_TYPE, "status_code=500"),
            (
                "HTML content type",
                500,
                '{"error_message": "ignored"}',
                {"Content-Type": "text/html"},
                "status_code=500",
            ),
            ("no content type", 403, '{"error_message": "ignored"}', {}, "status_code=403"),
        ]
        for name, status_code, body, headers, expected in cases:
            with self.subTest(name):
                client, _ = make_client(make_response(status_code, body, headers))

                with self.assertRaises(ClientError) as context:
                    client.get_version()

                self.assertEqual(str(context.exception), expected)
                self.assertEqual(context.exception.get_error_reason(), expected)

    def test_methods_raise_on_error_response(self):
        cases = [
            ("me", lambda client: client.me(), 500, ServerError),
            ("discover", lambda client: client.discover("http://example.org/"), 500, ServerError),
            ("import_feeds", lambda client: client.import_feeds("my opml data"), 500, ServerError),
            ("flush_history", lambda client: client.flush_history(), 500, ServerError),
            ("get_user_by_id", lambda client: client.get_user_by_id(123), 404, ResourceNotFound),
            ("delete_feed", lambda client: client.delete_feed(123), 404, ResourceNotFound),
            ("refresh_all_feeds", lambda client: client.refresh_all_feeds(), 401, AccessUnauthorized),
            ("update_entries", lambda client: client.update_entries([123], status="read"), 400, BadRequest),
            ("share_entry", lambda client: client.share_entry(123), 404, ResourceNotFound),
            ("unshare_entry", lambda client: client.unshare_entry(123), 404, ResourceNotFound),
            ("toggle_bookmark", lambda client: client.toggle_bookmark(123), 404, ResourceNotFound),
            ("save_entry", lambda client: client.save_entry(123), 403, AccessForbidden),
        ]
        for name, call, status_code, error_class in cases:
            with self.subTest(name):
                client, _ = make_client(make_response(status_code, {"error_message": "some error"}))

                with self.assertRaises(error_class):
                    call(client)

    def test_delete_with_unexpected_success_status_raises(self):
        # Deletions answer 204: a 200 means the request did not reach Miniflux, for example a login page.
        client, _ = make_client(make_response(200, "<html>Login</html>", {"Content-Type": "text/html"}))

        with self.assertRaises(ClientError) as context:
            client.delete_feed(123)

        self.assertEqual(context.exception.status_code, 200)


class TestClientSetup(unittest.TestCase):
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
        client, session = make_client(
            make_response(200, {"id": 123}), username="username", password="password", api_key="secret"
        )

        client.me()

        session.request.assert_called_once_with("GET", "http://localhost/v1/me", **API_KEY_REQUEST_OPTIONS)

    def test_base_url_with_trailing_slash(self):
        client, session = make_client(make_response(200, {"id": 123}), base_url="http://localhost/")

        client.me()

        session.request.assert_called_once_with("GET", "http://localhost/v1/me", **API_KEY_REQUEST_OPTIONS)

    def test_timeout(self):
        client, session = make_client(timeout=1.0)
        session.request.side_effect = Timeout()

        with self.assertRaises(Timeout):
            client.export()

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/export", **{**API_KEY_REQUEST_OPTIONS, "timeout": 1.0}
        )

    def test_default_session_not_shared(self):
        client_one = miniflux.Client("http://localhost", api_key="token-one")
        client_two = miniflux.Client("http://localhost", api_key="token-two")
        self.addCleanup(client_one.close)
        self.addCleanup(client_two.close)

        self.assertIsNot(client_one._session, client_two._session)

    def test_session_closed(self):
        client, session = make_client()

        client.close()

        session.close.assert_called_once()

    def test_context_manager_returns_client_and_closes_session(self):
        client, session = make_client()

        with client as entered:
            self.assertIs(entered, client)
            session.close.assert_not_called()

        session.close.assert_called_once()

    def test_context_manager_exit_on_error(self):
        client, session = make_client(make_response(500))

        # The error must leave the client's block, and not be caught inside it.
        with self.assertRaises(ServerError), client:
            client.get_version()

        session.close.assert_called_once()


class TestEndpoints(unittest.TestCase):
    def test_flush_history(self):
        client, session = make_client(make_response(202))

        result = client.flush_history()

        session.request.assert_called_once_with(
            "DELETE", "http://localhost/v1/flush-history", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_get_version(self):
        version = {
            "version": "dev",
            "commit": "HEAD",
            "build_date": "undefined",
            "go_version": "go1.21.1",
            "compiler": "gc",
            "arch": "amd64",
            "os": "darwin",
        }
        client, session = make_client(make_response(200, version))

        result = client.get_version()

        session.request.assert_called_once_with("GET", "http://localhost/v1/version", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, version)

    def test_get_me(self):
        client, session = make_client(
            make_response(200, {"id": 123, "username": "foobar"}), username="username", password="password"
        )

        result = client.me()

        session.request.assert_called_once_with("GET", "http://localhost/v1/me", **BASIC_AUTH_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "username": "foobar"})

    def test_discover(self):
        feeds = [{"url": "http://example.org/feed", "title": "Example", "type": "rss"}]
        client, session = make_client(make_response(200, feeds))

        result = client.discover("http://example.org/")

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/discover", json={"url": "http://example.org/"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, feeds)

    def test_discover_with_credentials(self):
        feeds = [{"url": "http://example.org/feed", "title": "Example", "type": "rss"}]
        client, session = make_client(make_response(200, feeds))

        result = client.discover("http://example.org/", username="foobar", password="secret", user_agent="Bot")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/discover",
            json={"url": "http://example.org/", "username": "foobar", "password": "secret", "user_agent": "Bot"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, feeds)

    def test_export(self):
        for method_name in ("export", "export_feeds"):
            with self.subTest(method_name):
                client, session = make_client(make_response(200, "<opml>feeds</opml>", {"Content-Type": "text/xml"}))

                result = getattr(client, method_name)()

                session.request.assert_called_once_with("GET", "http://localhost/v1/export", **API_KEY_REQUEST_OPTIONS)
                self.assertEqual(result, "<opml>feeds</opml>")

    def test_import(self):
        client, session = make_client(make_response(201, {"message": "Feeds imported successfully"}))

        result = client.import_feeds("<opml>feeds</opml>")

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/import", data="<opml>feeds</opml>", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"message": "Feeds imported successfully"})

    def test_get_feeds(self):
        feeds = [{"id": 123, "title": "Example"}]
        client, session = make_client(make_response(200, feeds))

        result = client.get_feeds()

        session.request.assert_called_once_with("GET", "http://localhost/v1/feeds", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, feeds)

    def test_get_category_feeds(self):
        feeds = [{"id": 123, "title": "Example", "category": {"id": 7}}]
        client, session = make_client(make_response(200, feeds))

        result = client.get_category_feeds(7)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/categories/7/feeds", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, feeds)

    def test_get_feed(self):
        client, session = make_client(make_response(200, {"id": 123, "title": "Example"}))

        result = client.get_feed(123)

        session.request.assert_called_once_with("GET", "http://localhost/v1/feeds/123", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "title": "Example"})

    def test_get_feed_icon(self):
        icon = {"id": 11, "mime_type": "image/x-icon", "data": "image/x-icon;base64,data"}
        for method_name in ("get_feed_icon", "get_icon_by_feed_id"):
            with self.subTest(method_name):
                client, session = make_client(make_response(200, icon))

                result = getattr(client, method_name)(123)

                session.request.assert_called_once_with(
                    "GET", "http://localhost/v1/feeds/123/icon", **API_KEY_REQUEST_OPTIONS
                )
                self.assertEqual(result, icon)

    def test_get_icon(self):
        icon = {"id": 11, "mime_type": "image/x-icon", "data": "image/x-icon;base64,data"}
        client, session = make_client(make_response(200, icon))

        result = client.get_icon(11)

        session.request.assert_called_once_with("GET", "http://localhost/v1/icons/11", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, icon)

    def test_create_feed(self):
        client, session = make_client(make_response(201, {"feed_id": 42}))

        result = client.create_feed("http://example.org/feed", 123)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": 123},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_no_category(self):
        client, session = make_client(make_response(201, {"feed_id": 42}))

        result = client.create_feed("http://example.org/feed")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": None},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_credentials(self):
        client, session = make_client(make_response(201, {"feed_id": 42}))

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
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_crawler_enabled(self):
        client, session = make_client(make_response(201, {"feed_id": 42}))

        result = client.create_feed("http://example.org/feed", 123, crawler=True)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds",
            json={"feed_url": "http://example.org/feed", "category_id": 123, "crawler": True},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_create_feed_with_custom_user_agent_and_crawler_disabled(self):
        client, session = make_client(make_response(201, {"feed_id": 42}))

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
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, 42)

    def test_update_feed(self):
        feed = {"id": 123, "crawler": True, "username": "test"}
        client, session = make_client(make_response(201, feed))

        result = client.update_feed(123, crawler=True, username="test")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/feeds/123",
            json={"crawler": True, "username": "test"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, feed)

    def test_delete_feed(self):
        client, session = make_client(make_response(204))

        result = client.delete_feed(123)

        session.request.assert_called_once_with("DELETE", "http://localhost/v1/feeds/123", **API_KEY_REQUEST_OPTIONS)
        self.assertIsNone(result)

    def test_refresh_all_feeds(self):
        client, session = make_client(make_response(204))

        result = client.refresh_all_feeds()

        session.request.assert_called_once_with("PUT", "http://localhost/v1/feeds/refresh", **API_KEY_REQUEST_OPTIONS)
        self.assertIs(result, True)

    def test_refresh_feed(self):
        client, session = make_client(make_response(204))

        result = client.refresh_feed(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/feeds/123/refresh", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_refresh_category(self):
        client, session = make_client(make_response(204))

        result = client.refresh_category(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/categories/123/refresh", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_get_feed_counters(self):
        counters = {"reads": {"123": 4}, "unreads": {"123": 2}}
        client, session = make_client(make_response(200, counters))

        result = client.get_feed_counters()

        session.request.assert_called_once_with("GET", "http://localhost/v1/feeds/counters", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, counters)

    def test_get_feed_entry(self):
        client, session = make_client(make_response(200, {"id": 456, "feed_id": 123}))

        result = client.get_feed_entry(123, 456)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/feeds/123/entries/456", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"id": 456, "feed_id": 123})

    def test_get_feed_entries(self):
        entries = {"total": 1, "entries": [{"id": 456, "feed_id": 123}]}
        client, session = make_client(make_response(200, entries))

        result = client.get_feed_entries(123)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/feeds/123/entries", params=None, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, entries)

    def test_get_feed_entries_with_direction_param(self):
        client, session = make_client(make_response(200, {"total": 0, "entries": []}))

        client.get_feed_entries(123, direction="asc")

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/feeds/123/entries", params={"direction": "asc"}, **API_KEY_REQUEST_OPTIONS
        )

    def test_import_entry(self):
        client, session = make_client(make_response(201, {"id": 1790}))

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
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, {"id": 1790})

    def test_import_entry_with_published_at_timestamp(self):
        client, session = make_client(make_response(201, {"id": 1790}))

        client.import_entry(123, url="http://example.org/article.html", published_at=1736200000)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds/123/entries/import",
            json={"url": "http://example.org/article.html", "published_at": 1736200000},
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_import_entry_when_existing(self):
        client, session = make_client(make_response(200, {"id": 1790}))

        result = client.import_entry(123, url="http://example.org/article.html")

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/feeds/123/entries/import",
            json={"url": "http://example.org/article.html"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, {"id": 1790})

    def test_import_entry_without_url(self):
        client, session = make_client()

        with self.assertRaises(ValueError):
            client.import_entry(123, url="")

        session.request.assert_not_called()

    def test_mark_feed_entries_as_read(self):
        client, session = make_client(make_response(204))

        client.mark_feed_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/feeds/123/mark-all-as-read", **API_KEY_REQUEST_OPTIONS
        )

    def test_mark_category_entries_as_read(self):
        client, session = make_client(make_response(204))

        client.mark_category_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/categories/123/mark-all-as-read", **API_KEY_REQUEST_OPTIONS
        )

    def test_mark_user_entries_as_read(self):
        client, session = make_client(make_response(204))

        client.mark_user_entries_as_read(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/users/123/mark-all-as-read", **API_KEY_REQUEST_OPTIONS
        )

    def test_get_entry(self):
        client, session = make_client(make_response(200, {"id": 123, "title": "Example"}))

        result = client.get_entry(123)

        session.request.assert_called_once_with("GET", "http://localhost/v1/entries/123", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "title": "Example"})

    def test_fetch_entry_content(self):
        content = {"content": "<p>Scraped content</p>", "reading_time": 2}
        client, session = make_client(make_response(200, content))

        result = client.fetch_entry_content(123)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/entries/123/fetch-content", params=None, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, content)

    def test_fetch_entry_content_with_update_content(self):
        content = {"content": "<p>Scraped content</p>", "reading_time": 2}
        client, session = make_client(make_response(200, content))

        result = client.fetch_entry_content(123, update_content=True)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries/123/fetch-content",
            params={"update_content": "true"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, content)

    def test_get_entries(self):
        entries = {"total": 1, "entries": [{"id": 123}]}
        client, session = make_client(make_response(200, entries))

        result = client.get_entries(status="unread", limit=10, offset=5)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"status": "unread", "limit": 10, "offset": 5},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, entries)

    def test_get_entries_with_before_param(self):
        client, session = make_client(make_response(200, {"total": 0, "entries": []}))

        client.get_entries(before=1736200000)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/entries", params={"before": 1736200000}, **API_KEY_REQUEST_OPTIONS
        )

    def test_get_entries_with_starred_param(self):
        client, session = make_client(make_response(200, {"total": 0, "entries": []}))

        client.get_entries(starred=True)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/entries", params={"starred": "true"}, **API_KEY_REQUEST_OPTIONS
        )

    def test_get_entries_with_starred_param_at_false(self):
        client, session = make_client(make_response(200, {"total": 0, "entries": []}))

        client.get_entries(starred=False, after_entry_id=123)

        session.request.assert_called_once_with(
            "GET",
            "http://localhost/v1/entries",
            params={"starred": "false", "after_entry_id": 123},
            **API_KEY_REQUEST_OPTIONS,
        )

    def test_get_entries_with_zero_offset(self):
        client, session = make_client(make_response(200, {"total": 0, "entries": []}))

        client.get_entries(offset=0, status="unread")

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/entries", params={"offset": 0, "status": "unread"}, **API_KEY_REQUEST_OPTIONS
        )

    def test_get_entry_ids(self):
        client, session = make_client(make_response(200, {"total": 2, "entry_ids": [456, 123]}))

        result = client.get_entry_ids()

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/entries/ids", params=None, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"total": 2, "entry_ids": [456, 123]})

    def test_get_entry_ids_with_filters(self):
        client, session = make_client(make_response(200, {"total": 1, "entry_ids": [123]}))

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
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, {"total": 1, "entry_ids": [123]})

    def test_get_entry_ids_query_string(self):
        client, session = make_client(make_response(200, {"total": 0, "entry_ids": []}))

        client.get_entry_ids(starred=True, status=["read", "unread"], tags=["a", "b"])

        # The endpoint rejects "True" and expects repeated parameters for lists.
        args, kwargs = session.request.call_args
        url = requests.Request("GET", args[1], params=kwargs["params"]).prepare().url
        self.assertEqual(
            url,
            "http://localhost/v1/entries/ids?starred=true&status=read&status=unread&tags=a&tags=b",
        )

    def test_get_entry_ids_with_bad_request(self):
        client, _ = make_client(
            make_response(400, {"error_message": "invalid feed_id parameter, must be a positive integer"})
        )

        with self.assertRaises(BadRequest) as context:
            client.get_entry_ids(feed_id=-1)

        self.assertEqual(str(context.exception), "invalid feed_id parameter, must be a positive integer")

    def test_update_entry_title(self):
        client, session = make_client(make_response(201, {"id": 123, "title": "New title"}))

        result = client.update_entry(entry_id=123, title="New title")

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/entries/123", json={"title": "New title"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"id": 123, "title": "New title"})

    def test_update_entry_content(self):
        client, session = make_client(make_response(201, {"id": 123, "content": "New content"}))

        result = client.update_entry(entry_id=123, content="New content")

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/entries/123", json={"content": "New content"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"id": 123, "content": "New content"})

    def test_update_entries_status(self):
        client, session = make_client(make_response(204))

        result = client.update_entries(entry_ids=[123, 456], status="read")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123, 456], "status": "read"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertIs(result, True)

    def test_update_entries_starred(self):
        client, session = make_client(make_response(204))

        result = client.update_entries(entry_ids=[123, 456], starred=False)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123, 456], "starred": False},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertIs(result, True)

    def test_update_entries_status_and_starred(self):
        client, session = make_client(make_response(204))

        result = client.update_entries([123], "unread", starred=True)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/entries",
            json={"entry_ids": [123], "status": "unread", "starred": True},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertIs(result, True)

    def test_update_entries_without_status_or_starred(self):
        client, session = make_client()

        with self.assertRaises(ValueError):
            client.update_entries(entry_ids=[123])

        session.request.assert_not_called()

    def test_toggle_bookmark(self):
        client, session = make_client(make_response(204))

        result = client.toggle_bookmark(123)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/entries/123/bookmark", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_share_entry(self):
        client, session = make_client(make_response(200, {"share_code": "ExampleShareCode"}))

        result = client.share_entry(123)

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/entries/123/share", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, "ExampleShareCode")

    def test_share_entry_created(self):
        client, session = make_client(make_response(201, {"share_code": "ExampleShareCode"}))

        result = client.share_entry(123)

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/entries/123/share", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, "ExampleShareCode")

    def test_share_entry_without_share_code(self):
        client, _ = make_client(make_response(200, {}))

        with self.assertRaises(ClientError) as context:
            client.share_entry(123)

        self.assertEqual(context.exception.status_code, 200)

    def test_unshare_entry(self):
        client, session = make_client(make_response(204))

        result = client.unshare_entry(123)

        session.request.assert_called_once_with(
            "DELETE", "http://localhost/v1/entries/123/share", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_save_entry(self):
        client, session = make_client(make_response(202))

        result = client.save_entry(123)

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/entries/123/save", **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_get_enclosure(self):
        client, session = make_client(make_response(200, {"id": 123, "mime_type": "audio/mpeg"}))

        result = client.get_enclosure(123)

        session.request.assert_called_once_with("GET", "http://localhost/v1/enclosures/123", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "mime_type": "audio/mpeg"})

    def test_update_enclosure(self):
        client, session = make_client(make_response(204))

        result = client.update_enclosure(123, media_progression=42)

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/enclosures/123", json={"media_progression": 42}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertIs(result, True)

    def test_get_categories(self):
        categories = [{"id": 1, "title": "All", "user_id": 1, "hide_globally": False}]
        client, session = make_client(make_response(200, categories))

        result = client.get_categories()

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/categories", params=None, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, categories)

    def test_get_categories_with_counts(self):
        categories = [
            {"id": 1, "title": "All", "user_id": 1, "hide_globally": False, "feed_count": 3, "total_unread": 7}
        ]
        client, session = make_client(make_response(200, categories))

        result = client.get_categories(counts=True)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/categories", params={"counts": "true"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, categories)

    def test_get_category_entry(self):
        client, session = make_client(make_response(200, {"id": 456, "feed": {"category": {"id": 123}}}))

        result = client.get_category_entry(123, 456)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/categories/123/entries/456", **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, {"id": 456, "feed": {"category": {"id": 123}}})

    def test_get_category_entries(self):
        entries = {"total": 1, "entries": [{"id": 456}]}
        client, session = make_client(make_response(200, entries))

        result = client.get_category_entries(123)

        session.request.assert_called_once_with(
            "GET", "http://localhost/v1/categories/123/entries", params=None, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, entries)

    def test_create_category(self):
        category = {"id": 2, "title": "News", "user_id": 1, "hide_globally": False}
        client, session = make_client(make_response(201, category))

        result = client.create_category("News")

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/categories", json={"title": "News"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, category)

    def test_create_category_hidden_globally(self):
        category = {"id": 2, "title": "News", "user_id": 1, "hide_globally": True}
        client, session = make_client(make_response(201, category))

        result = client.create_category("News", hide_globally=True)

        session.request.assert_called_once_with(
            "POST",
            "http://localhost/v1/categories",
            json={"title": "News", "hide_globally": True},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, category)

    def test_update_category(self):
        category = {"id": 2, "title": "Tech", "user_id": 1, "hide_globally": False}
        client, session = make_client(make_response(201, category))

        result = client.update_category(2, "Tech")

        session.request.assert_called_once_with(
            "PUT", "http://localhost/v1/categories/2", json={"id": 2, "title": "Tech"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, category)

    def test_update_category_hide_globally_only(self):
        category = {"id": 2, "title": "Tech", "user_id": 1, "hide_globally": False}
        client, session = make_client(make_response(201, category))

        result = client.update_category(2, hide_globally=False)

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/categories/2",
            json={"id": 2, "hide_globally": False},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, category)

    def test_delete_category(self):
        client, session = make_client(make_response(204))

        result = client.delete_category(7)

        session.request.assert_called_once_with("DELETE", "http://localhost/v1/categories/7", **API_KEY_REQUEST_OPTIONS)
        self.assertIsNone(result)

    def test_get_users(self):
        users = [{"id": 1, "username": "admin", "is_admin": True}]
        client, session = make_client(make_response(200, users))

        result = client.get_users()

        session.request.assert_called_once_with("GET", "http://localhost/v1/users", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, users)

    def test_get_user_by_id(self):
        client, session = make_client(make_response(200, {"id": 123, "username": "foobar"}))

        result = client.get_user_by_id(123)

        session.request.assert_called_once_with("GET", "http://localhost/v1/users/123", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "username": "foobar"})

    def test_get_user_by_username(self):
        client, session = make_client(make_response(200, {"id": 123, "username": "foobar"}))

        result = client.get_user_by_username("foobar")

        session.request.assert_called_once_with("GET", "http://localhost/v1/users/foobar", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, {"id": 123, "username": "foobar"})

    def test_create_user(self):
        for kwargs, is_admin in (({}, False), ({"is_admin": True}, True)):
            with self.subTest(is_admin=is_admin):
                user = {"id": 2, "username": "foobar", "is_admin": is_admin}
                client, session = make_client(make_response(201, user))

                result = client.create_user("foobar", "secret-password", **kwargs)

                session.request.assert_called_once_with(
                    "POST",
                    "http://localhost/v1/users",
                    json={"username": "foobar", "password": "secret-password", "is_admin": is_admin},
                    **API_KEY_REQUEST_OPTIONS,
                )
                self.assertEqual(result, user)

    def test_update_user(self):
        user = {"id": 123, "theme": "black", "language": "fr_FR"}
        client, session = make_client(make_response(201, user))

        result = client.update_user(123, theme="black", language="fr_FR")

        session.request.assert_called_once_with(
            "PUT",
            "http://localhost/v1/users/123",
            json={"theme": "black", "language": "fr_FR"},
            **API_KEY_REQUEST_OPTIONS,
        )
        self.assertEqual(result, user)

    def test_get_integrations_status(self):
        for has_integrations in (True, False):
            with self.subTest(has_integrations=has_integrations):
                client, session = make_client(make_response(200, {"has_integrations": has_integrations}))

                result = client.get_integrations_status()

                session.request.assert_called_once_with(
                    "GET", "http://localhost/v1/integrations/status", **API_KEY_REQUEST_OPTIONS
                )
                self.assertIs(result, has_integrations)

    def test_get_api_keys(self):
        api_keys = [{"id": 1, "description": "Test API Key"}]
        client, session = make_client(make_response(200, api_keys))

        result = client.get_api_keys()

        session.request.assert_called_once_with("GET", "http://localhost/v1/api-keys", **API_KEY_REQUEST_OPTIONS)
        self.assertEqual(result, api_keys)

    def test_create_api_key(self):
        api_key = {"id": 2, "description": "New API Key", "token": "some-token"}
        client, session = make_client(make_response(201, api_key))

        result = client.create_api_key("New API Key")

        session.request.assert_called_once_with(
            "POST", "http://localhost/v1/api-keys", json={"description": "New API Key"}, **API_KEY_REQUEST_OPTIONS
        )
        self.assertEqual(result, api_key)

    def test_delete_api_key(self):
        client, session = make_client(make_response(204))

        result = client.delete_api_key(1)

        session.request.assert_called_once_with("DELETE", "http://localhost/v1/api-keys/1", **API_KEY_REQUEST_OPTIONS)
        self.assertIsNone(result)


class RecordingAdapter(BaseAdapter):
    """
    Transport adapter that records every request it is given and answers it without network access.

    It runs underneath the real requests machinery, so redirects, authentication and URL
    normalization behave exactly as they would against a real server.
    """

    def __init__(self, respond=None):
        super().__init__()
        self.requests = []
        self._respond = respond or (lambda request: make_response(200, {}))

    def send(self, request, **kwargs):
        self.requests.append(request)
        response = self._respond(request)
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
            return make_response(302, headers={"Location": "http://attacker.example.net/collect"})
        return make_response(200, {})

    def test_redirect_to_another_host_is_not_followed(self):
        adapter = RecordingAdapter(self._redirect_to_attacker)
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))

        with self.assertRaises(UnexpectedRedirect):
            client.me()

        self.assertEqual([r.url for r in adapter.requests], ["http://miniflux.example.org/v1/me"])

    def test_redirect_raises_error_naming_the_target(self):
        # refresh_all_feeds() treats any status below 400 as success, so a redirect must not slip through.
        adapter = RecordingAdapter(self._redirect_to_attacker)
        client = miniflux.Client(self.BASE_URL, api_key="secret", session=self._session(adapter))

        with self.assertRaises(UnexpectedRedirect) as ctx:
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
        adapter = RecordingAdapter(lambda request: make_response(204 if request.method == "DELETE" else 200, {}))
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
