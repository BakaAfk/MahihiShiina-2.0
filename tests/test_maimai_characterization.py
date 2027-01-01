"""Offline characterization tests for maimai routes, cache expiration, and boundaries."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

from dashboard.maimai import routes, sega_cache
from dashboard.maimai.roulette import _chart_pool_versions


class MaimaiUploadAndErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_raw_upload_size_boundaries_and_invalid_json(self):
        # Exactly MAX_UPLOAD_BYTES passes size check (invalid JSON -> 400, not 413)
        exact_bytes = b" " * routes.MAX_UPLOAD_BYTES
        req_exact = Mock(
            content_type="application/json",
            read=AsyncMock(return_value=exact_bytes),
            query={},
        )
        resp_exact = await routes.handle_recommend_upload(req_exact)
        self.assertEqual(resp_exact.status, 400)

        # MAX_UPLOAD_BYTES + 1 -> 413 Payload Too Large
        over_bytes = b" " * (routes.MAX_UPLOAD_BYTES + 1)
        req_over = Mock(
            content_type="application/json",
            read=AsyncMock(return_value=over_bytes),
            query={},
        )
        resp_over = await routes.handle_recommend_upload(req_over)
        self.assertEqual(resp_over.status, 413)

        # Empty upload -> 400
        req_empty = Mock(
            content_type="application/json",
            read=AsyncMock(return_value=b""),
            query={},
        )
        resp_empty = await routes.handle_recommend_upload(req_empty)
        self.assertEqual(resp_empty.status, 400)

        # Invalid JSON text -> 400
        req_bad = Mock(
            content_type="application/json",
            read=AsyncMock(return_value=b"{not-valid-json"),
            query={},
        )
        resp_bad = await routes.handle_recommend_upload(req_bad)
        self.assertEqual(resp_bad.status, 400)

    async def test_multipart_upload_enforces_size_limit(self):
        chunks = [
            b"a" * (routes.MAX_UPLOAD_BYTES // 2 + 1),
            b"b" * (routes.MAX_UPLOAD_BYTES // 2 + 1),
        ]
        idx = 0

        async def read_chunk(_size: int = 65536) -> bytes:
            nonlocal idx
            if idx < len(chunks):
                out = chunks[idx]
                idx += 1
                return out
            return b""

        field = Mock(name="file")
        field.name = "file"
        field.read_chunk = read_chunk

        reader = Mock()
        reader.next = AsyncMock(side_effect=[field, None])

        request = Mock(
            content_type="multipart/form-data; boundary=test",
            multipart=AsyncMock(return_value=reader),
            query={},
        )
        resp = await routes.handle_recommend_upload(request)
        self.assertEqual(resp.status, 413)

    async def test_missing_artifacts_returns_503_on_health_and_meta(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(routes, "ARTIFACTS_DIR", Path(directory)),
            patch.object(routes, "_recommender", None),
        ):
            with self.assertRaises(routes.MaimaiUnavailableError) as ctx:
                routes._get_recommender()
            self.assertIn("catalog.json", str(ctx.exception))

            health = await routes.handle_health(Mock())
            self.assertEqual(health.status, 503)
            health_body = json.loads(health.text or "")
            self.assertIn("catalog.json", health_body["detail"])

            meta = await routes.handle_meta(Mock())
            self.assertEqual(meta.status, 503)

    async def test_chart_detail_404_and_unavailable_503(self):
        req = Mock(match_info={"sheet_id": "missing_id"})
        with patch.object(routes, "_get_recommender") as factory:
            factory.return_value.get_chart_detail.return_value = None
            resp_404 = await routes.handle_chart_detail(req)
        self.assertEqual(resp_404.status, 404)

        with patch.object(
            routes,
            "_get_recommender",
            side_effect=routes.MaimaiUnavailableError("missing"),
        ):
            resp_503 = await routes.handle_chart_detail(req)
        self.assertEqual(resp_503.status, 503)

    async def test_invalid_json_body_raises_http_bad_request(self):
        bad_req = Mock(json=AsyncMock(side_effect=json.JSONDecodeError("err", "", 0)))
        with self.assertRaises(web.HTTPBadRequest):
            await routes._read_json_body(bad_req)

    async def test_cancellation_propagates_out_of_run_json_operation(self):
        with (
            patch(
                "dashboard.maimai.routes.asyncio.to_thread",
                new_callable=AsyncMock,
                side_effect=asyncio.CancelledError,
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            await routes._run_json_operation(lambda: {"ok": True})

    async def test_shared_sega_cache_disabled_hides_list_and_forbids_delete(self):
        with patch.dict(os.environ, {"MAIMAI_SHARED_SEGA_CACHE": "0"}, clear=False):
            list_resp = await routes.handle_sega_cache_list(Mock())
            self.assertEqual(list_resp.status, 200)
            self.assertEqual(
                json.loads(list_resp.text or ""),
                {"profiles": [], "sharedCacheDisabled": True},
            )

            del_resp = await routes.handle_sega_cache_delete(
                Mock(match_info={"cache_key": "intl_abc"})
            )
            self.assertEqual(del_resp.status, 403)


class SegaCacheAndServerFallbackTests(unittest.TestCase):
    def test_disk_cache_roundtrip_and_session_expiration(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(sega_cache, "CACHE_DIR", Path(directory)),
            patch.object(sega_cache, "_SESSIONS", {}),
        ):
            key = sega_cache.make_cache_key("INTL", "PlayerOne")
            self.assertTrue(key.startswith("intl_"))
            self.assertIsNone(sega_cache.load_cache(key))

            saved = sega_cache.save_cache(
                key,
                {
                    "server": "intl",
                    "profile": {"playerName": "Tester", "displayedRating": 15000},
                    "b50Records": [{"title": "Song A"}],
                },
            )
            self.assertEqual(saved["cacheKey"], key)
            loaded = sega_cache.load_cache(key)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["profile"]["playerName"], "Tester")

            profiles = sega_cache.list_cached_profiles()
            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0]["b50Count"], 1)

            self.assertTrue(sega_cache.delete_cache(key))
            self.assertFalse(sega_cache.delete_cache(key))

            # Ephemeral RAM session expiration
            base_t = 1_000_000.0
            with patch("dashboard.maimai.sega_cache.time.time", return_value=base_t):
                sid = sega_cache.create_session("intl", {"_t": "abc"}, key, "Tester")
                sess = sega_cache.get_session(sid)
                self.assertIsNotNone(sess)
                assert sess is not None
                self.assertEqual(sess["cookies"], {"_t": "abc"})

            # Exactly at TTL boundary: still alive and slides expiry window forward
            boundary_t = base_t + sega_cache.SESSION_TTL_SECONDS
            with patch(
                "dashboard.maimai.sega_cache.time.time",
                return_value=boundary_t,
            ):
                self.assertIsNotNone(sega_cache.get_session(sid))

            # Past TTL from last access: pruned and returns None
            with patch(
                "dashboard.maimai.sega_cache.time.time",
                return_value=boundary_t + sega_cache.SESSION_TTL_SECONDS + 1.0,
            ):
                self.assertIsNone(sega_cache.get_session(sid))

    def test_watermark_extraction_and_recent_history_dedup(self):
        p1 = {
            "playDate": "2026/05/03 12:00",
            "title": "Song 3",
            "type": "dx",
            "difficulty": "master",
            "achievementRate": 100.5,
        }
        p2 = {
            "playDate": "2026/05/02 12:00",
            "title": "Song 2",
            "type": "dx",
            "difficulty": "master",
            "achievementRate": 99.8,
        }
        p3 = {
            "playDate": "2026/05/01 12:00",
            "title": "Song 1",
            "type": "dx",
            "difficulty": "master",
            "achievementRate": 99.0,
        }
        sig2 = sega_cache.make_play_signature(p2)
        new_plays, hit = sega_cache.extract_new_plays_until_watermark(
            [p1, p2, p3], sig2
        )
        self.assertTrue(hit)
        self.assertEqual(new_plays, [p1])

        merged = sega_cache.prepend_recent_history([p1, p2], [p2, p3], max_len=2)
        self.assertEqual(merged, [p1, p2])

    def test_chart_pool_versions_server_fallback_contract(self):
        versions = {"intl": ["PRiSM", "CiRCLE"], "jp": ["CiRCLE PLUS"]}
        self.assertEqual(
            _chart_pool_versions("auto", versions), ("intl", {"PRiSM", "CiRCLE"})
        )
        self.assertEqual(_chart_pool_versions("jp", versions), ("jp", {"CiRCLE PLUS"}))
        self.assertEqual(
            _chart_pool_versions("all", versions), ("all", {"PRiSM", "CiRCLE"})
        )
        self.assertEqual(
            _chart_pool_versions("unknown", versions), ("unknown", {"PRiSM", "CiRCLE"})
        )
