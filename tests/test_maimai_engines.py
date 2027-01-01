"""Offline unit tests for SEGA HTML parsers, Tournament 1v1 draft/pool, and Skillset Trainer."""

from __future__ import annotations

import unittest
from typing import Any

import numpy as np

from dashboard.maimai.recommender import MaimaiRecommenderV2, ach_to_rank_label
from dashboard.maimai.sega_fetcher import (
    _detect_captcha_or_login_block,
    _extract_profile,
    _parse_cookie_string,
    parse_play_date_jst_to_ts,
    parse_recent_playlog,
    parse_score_blocks,
)
from dashboard.maimai.tournament import (
    _match_player_scores_to_sheets,
    build_draft_sequence,
    generate_tournament_pool,
    normalize_match_format,
)
from dashboard.maimai.trainer import analyze_player_skills, build_training_ladder


class _FakeRecommender(MaimaiRecommenderV2):
    """Lightweight in-memory recommender subclass (zero disk artifacts)."""

    def __init__(self) -> None:
        self.tags = [
            {
                "id": 1,
                "pos": 0,
                "name": "Stamina",
                "name_ja": "体力",
                "group_name": "Physical",
                "description": "Stamina",
            },
            {
                "id": 2,
                "pos": 1,
                "name": "Slide",
                "name_ja": "スライド",
                "group_name": "Technique",
                "description": "Slide",
            },
            {
                "id": 3,
                "pos": 2,
                "name": "Speed",
                "name_ja": "高速",
                "group_name": "Physical",
                "description": "Speed",
            },
        ]
        self.charts: list[dict[str, Any]] = []
        self.dsht_to_idx: dict[str, int] = {}
        self.key_to_idx: dict[str, int] = {}
        self._lookup_by_norm: dict[tuple[str, str, str], int] = {}
        lvs: list[float] = []
        tag_rows: list[list[float]] = []
        skill_rows: list[list[float]] = []
        for i in range(30):
            lv = round(11.5 + (i % 15) * 0.2, 1)
            sid = f"dsht_{i:03d}"
            song_id = f"song_{i:03d}"
            title = f"Track {i}"
            diff = "expert" if i % 3 == 0 else "master"
            t_vec = [1.0 if (i % 3 == j) else 0.0 for j in range(3)]
            c_tags = [str(self.tags[i % 3]["name"])]
            self.charts.append(
                {
                    "idx": i,
                    "sheetId": sid,
                    "songId": song_id,
                    "title": title,
                    "artist": f"Artist {i}",
                    "category": "maimai",
                    "type": "dx",
                    "difficulty": diff,
                    "level": f"{int(lv)}{'+' if lv % 1 >= 0.6 else ''}",
                    "internalLevelValue": lv,
                    "bpm": 150 + i * 2,
                    "version": "CiRCLE" if i % 4 == 0 else "PRiSM",
                    "releaseDate": "2026-01-01",
                    "noteDesigner": "Tester",
                    "noteCounts": {
                        "total": 600,
                        "tap": 350,
                        "hold": 50,
                        "slide": 150,
                        "touch": 30,
                        "break": 20,
                    },
                    "coverUrl": "",
                    "tags": c_tags,
                    "serverIds": ["intl", "jp"],
                    "inParquet": True,
                    "playCount": 5000 + i * 100,
                    "scoreability": 0.05 * ((i % 5) - 2),
                    "isNew": i % 4 == 0,
                }
            )
            self.dsht_to_idx[sid] = i
            self.key_to_idx[f"{title}|dx|{diff}"] = i
            self._lookup_by_norm[(title.lower(), "dx", diff)] = i
            lvs.append(lv)
            tag_rows.append(t_vec)
            skill_rows.append(t_vec)

        self.n_charts = len(self.charts)
        self.lv_arr = np.array(lvs, dtype=np.float32)
        self.tag_mat = np.array(tag_rows, dtype=np.float32)
        self.F_skill = np.array(skill_rows, dtype=np.float32)
        self.pop_norm = np.linspace(0.2, 0.9, len(self.charts), dtype=np.float32)

    def parse_b50_payload(self, raw_data: Any) -> tuple[list[dict[str, Any]], int]:
        parsed: list[dict[str, Any]] = []
        for entry in raw_data or []:
            sid = entry.get("sheetId")
            if sid in self.dsht_to_idx:
                c = self.charts[self.dsht_to_idx[sid]]
                ach = float(entry["achievementRate"])
                parsed.append(
                    {
                        "idx": c["idx"],
                        "sheetId": sid,
                        "songId": c["songId"],
                        "title": c["title"],
                        "achievementRate": ach,
                        "rank": ach_to_rank_label(ach),
                        "internalLevelValue": c["internalLevelValue"],
                        "rating": 260,
                    }
                )
        return parsed, 0

    def _fit_skill_curve(self, parsed_b50: list[dict[str, Any]]):
        return (lambda lv: max(92.0, min(100.7, 100.2 - (lv - 12.5) * 0.6))), {
            "count": len(parsed_b50)
        }

    def _lookup_chart_idx(
        self, title: str, chart_type: str, difficulty: str
    ) -> int | None:
        return self._lookup_by_norm.get(
            (
                title.strip().lower(),
                chart_type.strip().lower(),
                difficulty.strip().lower(),
            )
        )


def _make_synthetic_recommender() -> MaimaiRecommenderV2:
    return _FakeRecommender()


class SegaFetcherParserTests(unittest.TestCase):
    def test_cookie_parser_date_parser_and_block_detection(self):
        cookies = _parse_cookie_string("_t=abc123; userId=42; clal=xyz")
        self.assertEqual(cookies, {"_t": "abc123", "userId": "42", "clal": "xyz"})

        ts = parse_play_date_jst_to_ts("2026/05/01 12:30")
        self.assertIsNotNone(ts)
        self.assertIsNone(parse_play_date_jst_to_ts("invalid"))

        self.assertIsNotNone(
            _detect_captcha_or_login_block(
                "<html><body>g-recaptcha</body></html>", "https://example.test"
            )
        )
        self.assertIsNone(
            _detect_captcha_or_login_block(
                "<html><body>OK player home</body></html>",
                "https://maimaidx-eng.com/maimai-mobile/home/",
            )
        )

    def test_extract_profile_score_blocks_and_recent_playlog_from_html_fixtures(self):
        profile_html = """
        <div class="name_block">ShiinaPlayer</div>
        <div class="rating_block">15,432</div>
        <img src="https://maimaidx-eng.com/maimai-mobile/img/course/course_rank_10.png" />
        """
        prof = _extract_profile(profile_html)
        self.assertEqual(prof["playerName"], "ShiinaPlayer")
        self.assertEqual(prof["displayedRating"], 15432)
        self.assertEqual(prof["courseRankId"], 10)

        scores_html = """
        <div>
          <img src="/img/music_dx.png" />
          <div class="music_master_score_back">
            <div class="music_name_block">PANDORA PARADOXXX</div>
            <div class="music_score_block">100.5123%</div>
            <img src="/img/music_icon_applus.png" />
            <img src="/img/music_icon_fdx.png" />
          </div>
        </div>
        <div class="music_expert_score_back">
          <img src="/img/music_standard.png" />
          <div class="music_name_block">Oshama Scramble!</div>
          <div class="music_score_block">99.2500%</div>
          <img src="/img/music_icon_fc.png" />
        </div>
        """
        scores = parse_score_blocks(scores_html)
        self.assertEqual(len(scores), 2)
        self.assertEqual(
            scores[0],
            {
                "title": "PANDORA PARADOXXX",
                "type": "dx",
                "difficulty": "master",
                "achievementRate": 100.5123,
                "fc": "AP+",
                "fs": "FDX",
            },
        )
        self.assertEqual(scores[1]["type"], "std")
        self.assertEqual(scores[1]["difficulty"], "expert")
        self.assertEqual(scores[1]["fc"], "FC")

        playlog_html = """
        <div class="p_10 t_l f_0 v_b">
          <div class="sub_title"><span class="v_b">2026/05/03 19:45</span></div>
          <div class="basic_block p_5 f_13 break"><span>14</span>Umiyuri Kaiteitan</div>
          <img src="/img/music_dx.png" />
          <img src="/img/diff_master.png" />
          <div class="playlog_achievement_txt">100.6200%</div>
          <div class="playlog_score_block">1,842 / 1,920</div>
          <img src="/img/music_icon_ap.png" />
          <img src="/img/music_icon_fsplus.png" />
        </div>
        """
        recent = parse_recent_playlog(playlog_html)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["title"], "Umiyuri Kaiteitan")
        self.assertEqual(recent[0]["achievementRate"], 100.62)
        self.assertEqual(recent[0]["dxScore"], 1842)
        self.assertEqual(recent[0]["dxScoreMax"], 1920)
        self.assertEqual(recent[0]["playDate"], "2026/05/03 19:45")
        self.assertEqual(recent[0]["fc"], "AP")
        self.assertEqual(recent[0]["fs"], "FS+")


class TournamentAndTrainerTests(unittest.TestCase):
    def test_abba_snake_draft_formats_and_tournament_pool_generation(self):
        self.assertEqual(normalize_match_format("credit4"), "credit4")
        self.assertEqual(normalize_match_format(None, best_of=3), "bo3")
        self.assertEqual(normalize_match_format("unknown", best_of=7), "bo7")

        steps_credit4 = build_draft_sequence(8, "credit4", first_player="A")
        picks = [s for s in steps_credit4 if s["action"] == "pick"]
        bans = [s for s in steps_credit4 if s["action"] == "ban"]
        self.assertEqual(len(picks), 4)
        self.assertEqual(len(bans), 4)
        self.assertEqual([p["player"] for p in picks], ["B", "A", "A", "B"])

        steps_bo5 = build_draft_sequence(10, "bo5", first_player="B")
        self.assertEqual(steps_bo5[0]["player"], "B")
        self.assertEqual(sum(1 for s in steps_bo5 if s["action"] == "pick"), 4)

        rec = _make_synthetic_recommender()
        b50_a = [
            {"sheetId": f"dsht_{i:03d}", "achievementRate": 99.5} for i in range(6)
        ]
        b50_b = [
            {"sheetId": f"dsht_{i:03d}", "achievementRate": 99.2} for i in range(3, 9)
        ]
        pool = generate_tournament_pool(
            rec,
            pool_size=8,
            match_format="credit4",
            server="intl",
            level_min=11.0,
            level_max=15.0,
            player_a_b50=b50_a,
            player_b_b50=b50_b,
        )
        self.assertEqual(pool["poolSize"], 8)
        self.assertEqual(pool["tracksToPlay"], 4)
        self.assertFalse(pool["hasTiebreaker"])
        self.assertEqual(len(pool["pool"]), 8)

        # Anti-grind first_after_pool picks chronologically FIRST play >= cutoff
        cutoff_ts = parse_play_date_jst_to_ts("2026/05/03 19:00")
        assert cutoff_ts is not None
        recent = [
            {
                "title": "Track 1",
                "type": "dx",
                "difficulty": "master",
                "achievementRate": 100.8,
                "playDate": "2026/05/03 19:30",
            },
            {
                "title": "Track 1",
                "type": "dx",
                "difficulty": "master",
                "achievementRate": 99.4,
                "playDate": "2026/05/03 19:05",
            },
            {
                "title": "Track 1",
                "type": "dx",
                "difficulty": "master",
                "achievementRate": 100.9,
                "playDate": "2026/05/03 18:00",
            },
        ]
        matched = _match_player_scores_to_sheets(
            rec,
            ["dsht_001"],
            recent_records=recent,
            all_records=[],
            source_mode="first_after_pool",
            pool_generated_at_ts=cutoff_ts,
        )
        self.assertEqual(matched["dsht_001"]["achievementRate"], 99.4)
        self.assertEqual(matched["dsht_001"]["playDate"], "2026/05/03 19:05")

    def test_skillset_trainer_analysis_and_three_stage_ladder(self):
        rec = _make_synthetic_recommender()
        b50 = [
            {
                "sheetId": f"dsht_{i:03d}",
                "achievementRate": 99.8 if i % 3 == 0 else 97.5,
            }
            for i in range(12)
        ]
        analysis = analyze_player_skills(rec, raw_b50=b50)
        self.assertEqual(len(analysis["skills"]), 3)
        self.assertIn("baseLevel", analysis)

        plan = build_training_ladder(
            rec,
            skill_name="Slide",
            server="intl",
            raw_b50=b50,
        )
        self.assertEqual(plan["selectedSkill"]["name"], "Slide")
        self.assertEqual(
            [st["id"] for st in plan["stages"]], ["warmup", "core", "push"]
        )
        total_drills = sum(len(st["charts"]) for st in plan["stages"])
        self.assertGreater(total_drills, 0)
