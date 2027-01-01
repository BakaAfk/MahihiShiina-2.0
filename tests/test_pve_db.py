from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from utils.economy_db import EconomyDB, InsufficientFundsError
from utils.pve_db import PveDB, PveError


class TestPveDatabaseACID(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_economy.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 111222333
        self.uid = 999888777

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_atomic_hunt_boss_and_forge_transactions(self):
        """SPEC §12.7: Transaction săn (Linh Lực / SC / Tu Vi / item / transactions) nguyên tử, không deadlock."""
        # Chọn Lưu Phái lần đầu -> tự động nhận 1 Chủ Khí nhập môn
        profile = self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        self.assertEqual(profile["school_id"], "kiem_tu")
        self.assertEqual(len(profile["equipped"]), 1)

        # Săn Yêu x5 ở Tầng 1 -> trừ Linh Lực, cộng SC + Tu Vi + mở Tầng 2, ghi vào bảng transactions
        res = self.pve_db.execute_hunt_batch(
            self.gid, self.uid, floor=1, runs=5, seed=42
        )
        self.assertEqual(res["runs_executed"], 5)
        self.assertGreaterEqual(res["wins"], 3)
        self.assertTrue(res["unlocked_next_floor"])
        self.assertEqual(res["new_tower_floor"], 2)
        self.assertGreater(res["sc_gained"], 0)
        self.assertGreater(res["tuvi_gained"], 0)

        wallet = self.eco_db.get_wallet(self.gid, self.uid)
        self.assertEqual(wallet["balance"], res["balance_after"])
        cult = self.eco_db.get_cultivation_profile(self.gid, self.uid)
        self.assertEqual(cult["exp"], res["tuvi_gained"])

        # Kiểm tra bảng transactions có bản ghi pve_reward
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            tx = conn.execute(
                "SELECT * FROM transactions WHERE guild_id = ? AND user_id = ? AND tx_type = 'pve_reward'",
                (str(self.gid), str(self.uid)),
            ).fetchone()
            self.assertIsNotNone(tx)
            self.assertEqual(int(tx["delta"]), res["sc_gained"])

        # Kiểm tra Cường Hóa: thiếu SC sẽ rollback nguyên tử (không trừ Huyền Thiết)
        self.pve_db.admin_give_resource(self.gid, self.uid, "huyen_thiet", 10)
        weapon_id = profile["equipped"][0]["id"]
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE wallets SET balance = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        with self.assertRaises(InsufficientFundsError):
            self.pve_db.enhance_item(self.gid, self.uid, weapon_id[:6], seed=1)
        st_after_fail = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(st_after_fail["huyen_thiet"], 10 + res["stones_gained"])

        # Đủ SC -> Cường Hóa thành công
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE wallets SET balance = 5000 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        enh_res = self.pve_db.enhance_item(self.gid, self.uid, weapon_id[:6], seed=1)
        self.assertTrue(enh_res["outcome"].success)
        self.assertEqual(enh_res["outcome"].new_level, 1)

    def test_boss_session_persistence_and_idempotency(self):
        self._check_boss_session(finishing_blow=False)

    def test_boss_victory_grants_one_realm_stone_once(self):
        self._check_boss_session(finishing_blow=True)

    def _check_boss_session(self, *, finishing_blow: bool) -> None:
        self.pve_db.choose_initial_school(self.gid, self.uid, "binh_gia")
        # Mở tới Tầng 5 và cấp đủ Tu Vi để đánh boss Tầng 5
        self.eco_db.add_cultivation_exp(self.gid, self.uid, 3500)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_characters SET tower_floor = 5 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )

        sess = self.pve_db.start_or_resume_boss_session(
            self.gid, self.uid, floor=5, seed=2026
        )
        self.assertFalse(sess["resumed"])
        self.assertEqual(sess["status"], "active")

        # Gọi start lần nữa sẽ khôi phục đúng session đang active thay vì trừ Linh Lực lần 2
        resumed = self.pve_db.start_or_resume_boss_session(
            self.gid, self.uid, floor=5, seed=9999
        )
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["id"], sess["id"])

        # Bấm sai lượt cũ -> bị từ chối
        with self.assertRaises(PveError):
            self.pve_db.step_boss_session(
                self.gid, self.uid, sess["id"], sess["turn"] + 5, "basic"
            )

        def stones() -> int:
            return self.eco_db.get_cultivation_profile(self.gid, self.uid)[
                "realm_stones"
            ]

        if finishing_blow:
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute(
                    "UPDATE pve_boss_sessions SET state_json = json_set(state_json, '$.enemy.cur_hp', 1) WHERE id = ?",
                    (sess["id"],),
                )

        before = stones()
        # Đánh tự động đến hết trận -> chốt thưởng 1 lần duy nhất
        done = self.pve_db.step_boss_session(
            self.gid, self.uid, sess["id"], sess["turn"], "auto"
        )
        self.assertIn(done["status"], ("won", "lost"))
        self.assertIsNotNone(done["settlement"])
        if finishing_blow:
            self.assertEqual(done["status"], "won")
        expected = before + int(done["status"] == "won")
        if done["status"] == "won":
            self.assertEqual(done["settlement"]["realm_stones_gained"], 1)
        self.assertEqual(stones(), expected)

        # Bấm lại trên session đã kết thúc -> từ chối idempotent
        with self.assertRaises(PveError):
            self.pve_db.step_boss_session(
                self.gid, self.uid, sess["id"], done["turn"], "basic"
            )
        self.assertEqual(stones(), expected)


if __name__ == "__main__":
    unittest.main()
