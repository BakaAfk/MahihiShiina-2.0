"""HTTP contracts for the maimai handlers without a live server or model files."""

import asyncio
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

from dashboard.maimai import routes
from dashboard.maimai.roulette import spin_roulette
from dashboard.maimai.sega_cache import merge_records


class ChartSelectionTests(unittest.TestCase):
    def test_auto_all_and_unknown_servers_keep_distinct_filters(self):
        chart = {
            "sheetId": "chart",
            "songId": "track",
            "serverIds": ["intl"],
            "internalLevelValue": 12,
            "difficulty": "expert",
            "type": "dx",
            "version": "CiRCLE",
            "tags": [],
        }
        rec = Mock(charts=[chart])
        for server, size in (("auto", 1), ("all", 1), ("unknown", 0), ("jp", 0)):
            with self.subTest(server=server):
                result = spin_roulette(
                    rec,
                    server=server,
                    pool="b35",
                    difficulties=["Expert"],
                    chart_types=["DX"],
                )
                self.assertEqual(result["poolSize"], 0)
                with patch("dashboard.maimai.roulette._format_track", return_value={}):
                    result = spin_roulette(
                        rec,
                        server=server,
                        pool="b15",
                        difficulties=["Expert"],
                        chart_types=["DX"],
                    )
                self.assertEqual(result["poolSize"], size)


class ScoreMergeTests(unittest.TestCase):
    def test_scores_and_badges_improve_independently_without_mutating_input(self):
        original = {"title": "A", "achievementRate": 99, "fc": "AP", "dxScore": 100}
        update = {
            "title": "A",
            "type": "dx",
            "difficulty": "master",
            "achievementRate": 98,
            "fc": "FC",
            "fs": "FS+",
            "dxScore": 105,
            "dxScoreMax": 150,
        }
        other = {"title": "A", "difficulty": "expert"}
        merged = merge_records(
            [original], [update, other, dict(update, dxScoreMax=160)]
        )
        self.assertEqual(
            merged, [dict(original, fs="FS+", dxScore=105, dxScoreMax=150), other]
        )
        self.assertEqual(original["dxScore"], 100)
        self.assertNotIn("fs", original)
        self.assertIsNot(merged[1], other)


class MaimaiRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_and_demo_reuse_the_same_model_error_response(self):
        request = Mock(
            content_type="application/json",
            read=AsyncMock(return_value=b"[]"),
            query={},
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(routes, "DEMO_B50_PATH", Path(directory) / "demo.json"),
            patch.object(
                routes, "_get_recommender", side_effect=ValueError("bad input")
            ),
        ):
            routes.DEMO_B50_PATH.write_text("[]", encoding="utf-8")
            for handler in (routes.handle_demo, routes.handle_recommend_upload):
                response = await handler(request)
                self.assertEqual(response.status, 400)
                self.assertEqual(
                    json.loads(response.text or ""), {"detail": "bad input"}
                )

    async def test_recommend_runs_off_loop_and_preserves_limits(self):
        request = Mock(json=AsyncMock(return_value={"b50": [], "topK": 999}))
        event_thread = threading.get_ident()

        def recommend(**kwargs):
            self.assertNotEqual(threading.get_ident(), event_thread)
            self.assertEqual(kwargs["raw_b50"], [])
            self.assertEqual(kwargs["top_k"], 200)
            self.assertEqual(kwargs["mode"], "balanced")
            return {"charts": []}

        with patch.object(routes, "_get_recommender") as factory:
            factory.return_value.recommend.side_effect = recommend
            response = await routes.handle_recommend(request)

        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/json")
        payload = json.loads(response.text or "")
        self.assertEqual(payload["charts"], [])
        self.assertIsInstance(payload["latencyMs"], float)

    async def test_missing_input_short_circuits_before_model_load(self):
        with patch.object(routes, "_get_recommender") as factory:
            response = await routes.handle_recommend(
                Mock(json=AsyncMock(return_value={}))
            )
            factory.assert_not_called()
        self.assertEqual(response.status, 400)
        self.assertEqual(
            json.loads(response.text or ""),
            {"detail": "Thiếu trường 'b50' trong request."},
        )

    async def test_model_and_input_errors_have_distinct_status_codes(self):
        for handler in (
            routes.handle_recommend,
            routes.handle_roulette_spin,
            routes.handle_dan_generate,
            routes.handle_tournament_pool,
            routes.handle_tournament_check_scores,
            routes.handle_trainer_plan,
        ):
            for error, status in (
                (routes.MaimaiUnavailableError, 503),
                (ValueError, 400),
            ):
                with self.subTest(handler=handler.__name__, status=status):
                    request = Mock(json=AsyncMock(return_value={"b50": []}))
                    with patch.object(
                        routes, "_get_recommender", side_effect=error("lỗi")
                    ):
                        response = await handler(request)
                    self.assertEqual(response.status, status)
                    self.assertEqual(json.loads(response.text or ""), {"detail": "lỗi"})

    async def test_body_validation_and_unexpected_exceptions_propagate(self):
        with self.assertRaises(web.HTTPBadRequest):
            await routes.handle_recommend(Mock(json=AsyncMock(return_value=[])))
        for error in (RuntimeError, asyncio.CancelledError):
            with (
                self.subTest(error=error),
                patch.object(routes, "_get_recommender", side_effect=error),
                self.assertRaises(error),
            ):
                await routes.handle_recommend(
                    Mock(json=AsyncMock(return_value={"b50": []}))
                )
