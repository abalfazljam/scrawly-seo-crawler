"""Client for the Scrawly Connector WordPress plugin.

Exposes the same method surface as `WPClient` (get_post_meta / update_post_meta /
resolve_post_id / detect_seo_plugins / redirects) so `WPFixer` can use it
unchanged — but authenticates with the plugin's connection key (X-Scrawly-Key)
instead of Application Passwords, and lets the plugin map logical SEO fields to
the active plugin's meta keys server-side.

Tries the `?rest_route=` REST form first (works on any site regardless of whether
pretty permalinks are enabled) and falls back to `/wp-json/...` when a host
disables the query form. The form that worked is reused for the whole session.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from sentinelseo.wp.client import WPConflictError

_USER_AGENT = "Scrawly (+https://scrawly.app)"

_HINTS = {
    401: "The connection key does not match this site. Copy it again from Scrawly Connector.",
    403: "A firewall or security plugin on the site blocked the request. Allow the scrawly/v1 REST route.",
    404: "The Scrawly Connector plugin is not active on this site, or the site URL is wrong.",
    429: "The site is limiting requests. Try again in a minute.",
    503: "The site's server is busy or in maintenance mode. Try again later.",
}


class ScrawlyConnectionError(RuntimeError):
    """The site refused or blocked the connector request. Safe to show to the user."""


def _route(path: str) -> str:
    return f"/scrawly/v1{path}"


def _describe(resp: httpx.Response) -> str:
    """Turn a failed response into a plain sentence, keeping WordPress's own message."""
    msg = ""
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        msg = str(data.get("message") or "").strip()
    if msg:
        text = f"The site refused the connection (HTTP {resp.status_code}): {msg}"
    elif resp.status_code in (401, 403, 406) and "html" in resp.headers.get(
        "content-type", ""
    ):
        text = (
            f"The site answered with a web page, not JSON (HTTP {resp.status_code}). "
            "A firewall or security plugin intercepted the request."
        )
    else:
        text = f"The site returned HTTP {resp.status_code}."
    hint = _HINTS.get(resp.status_code)
    if hint:
        text += f" {hint}"
    return text


def _describe_network(exc: httpx.HTTPError) -> str:
    """Explain a transport failure without leaking the request URL's query."""
    if isinstance(exc, httpx.TimeoutException):
        return "The site did not answer in 15 seconds. Check that the site is online and try again."
    if isinstance(exc, httpx.TooManyRedirects):
        return "The site redirected too many times. Check the site URL (http or https, with or without www)."
    return "Scrawly could not reach the site. Check the site URL and the internet connection."


class ScrawlyConnectorClient:
    def __init__(self, base_url: str, connection_key: str):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(
            base_url=self.base_url,
            headers={"X-Scrawly-Key": connection_key, "User-Agent": _USER_AGENT},
            timeout=15.0,
            follow_redirects=True,
        )
        # None = not known yet; then True = /wp-json/... and False = ?rest_route=.
        self._pretty: Optional[bool] = None

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        forms: List[bool] = [self._pretty] if self._pretty is not None else [False, True]
        last: Optional[httpx.Response] = None
        for pretty in forms:
            url = f"/wp-json/scrawly/v1{path}" if pretty else "/"
            params = None if pretty else {"rest_route": _route(path)}
            try:
                resp = self.client.request(method, url, params=params, **kw)
            except httpx.HTTPError as exc:
                raise ScrawlyConnectionError(_describe_network(exc)) from exc
            if resp.status_code in (403, 404) and self._pretty is None and not pretty:
                # The query form is disabled or blocked here: try /wp-json/ before giving up.
                last = resp
                continue
            self._pretty = pretty
            if resp.is_error:
                raise ScrawlyConnectionError(_describe(resp))
            return resp
        assert last is not None
        raise ScrawlyConnectionError(_describe(last))

    def _get(self, path: str) -> httpx.Response:
        return self._request("GET", path)

    def _post(self, path: str, json: Dict[str, Any]) -> httpx.Response:
        return self._request("POST", path, json=json)

    def _delete(self, path: str) -> httpx.Response:
        return self._request("DELETE", path)

    def status(self) -> Dict[str, Any]:
        resp = self._get("/status")
        data: Dict[str, Any] = resp.json()
        return data

    def detect_seo_plugins(self) -> str:
        try:
            sp = self.status().get("seo_plugin", "none")
        except Exception:
            sp = "none"
        if sp == "both":
            raise WPConflictError("Both Yoast and RankMath active. Write refused (V06).")
        return "connector"

    def resolve_post_id(self, url: str) -> Optional[int]:
        resp = self._post("/resolve", {"url": url})
        pid = resp.json().get("post_id")
        return int(pid) if pid else None

    def get_post_meta(self, post_id: int) -> Dict[str, Any]:
        resp = self._get(f"/post-meta/{post_id}")
        data: Dict[str, Any] = resp.json()
        return data

    def update_post_meta(self, post_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        resp = self._post(f"/post-meta/{post_id}", payload)
        data: Dict[str, Any] = resp.json()
        return data

    def get_redirects(self) -> List[Dict[str, Any]]:
        resp = self._get("/redirects")
        items: List[Dict[str, Any]] = resp.json().get("items", [])
        return items

    def create_redirect(
        self, source_url: str, target_url: str, match_type: str = "url"
    ) -> Dict[str, Any]:
        resp = self._post(
            "/redirects", {"source": source_url, "target": target_url, "code": 301}
        )
        data: Dict[str, Any] = resp.json()
        return data

    def delete_redirect(self, redirect_id: int) -> bool:
        self._delete(f"/redirects/{redirect_id}")
        return True
