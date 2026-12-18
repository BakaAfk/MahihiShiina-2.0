from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from utils.economy_db import EconomyDB
from utils.pve_db import PveDB, PveError


class TestPveRaidConcurrency(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_raid.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 555666777

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_100_concurrent_raid_hits_never_desync_or_go_negative(self):
        """SPEC §12.7: 100 lượt đánh Hung Thú song song (threads) -> tổng đóng góp == max_hp - hp, không âm; chốt thưởng idempotent."""
        # Tạo 40 người chơi đủ điều kiện (Luyện Khí realm_idx=1, Cấp >= 10 -> exp >= 10_000)
        user_ids = [10_000 + i for i in range(40)]
        for uid in user_ids:
            self.pve_db.choose_initial_school(self.gid, uid, "kiem_tu")
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute(
                    "UPDATE user_cultivation SET realm_idx = 1, exp = 12000 WHERE guild_id = ? AND user_id = ?",
                    (str(self.gid), str(uid)),
                )

        raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, force=True, seed=123)
        self.assertIsNotNone(raid)
        rid = raid["id"]

        # Đặt max_hp = 55_000 để 100 lượt đánh (mỗi lượt 750 dmg = 75_000 tổng) chắc chắn hạ gục boss giữa chừng
        max_hp = 55_000
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute("UPDATE pve_raids SET max_hp = ?, hp = ? WHERE id = ?", (max_hp, max_hp, rid))

        # Lập danh sách 100 lượt đánh từ 40 người chơi (mỗi người tối đa 3 vé)
        hit_jobs: list[int] = []
        for idx in range(100):
            hit_jobs.append(user_ids[idx % len(user_ids)])

        def _worker(uid: int) -> int:
            try:
                out = self.pve_db.attack_raid_boss(
                    self.gid,
                    uid,
                    raid_id=rid,
                    raw_damage_override=750,
                    seed=uid,
                )
                return int(out["recorded_damage"])
            except PveError:
                # Khi Hung Thú đã về 0 HP giữa chừng, các luồng đến sau phải nhận lỗi sạch và ghi 0 sát thương
                return 0

        with ThreadPoolExecutor(max_workers=16) as pool:
            recorded_list = list(pool.map(_worker, hit_jobs))

        overview = self.pve_db.get_current_raid_overview(self.gid)
        final_raid = overview["raid"]
        self.assertEqual(final_raid["hp"], 0, "Sinh Lực Hung Thú phải dừng đúng ở 0, không bao giờ âm")
        self.assertEqual(final_raid["status"], "killed")
        self.assertIsNotNone(final_raid["killer_id"])

        total_from_threads = sum(recorded_list)
        total_in_db = overview["total_damage"]
        self.assertEqual(total_from_threads, max_hp - final_raid["hp"])
        self.assertEqual(total_in_db, max_hp - final_raid["hp"])

        # Chốt thưởng idempotent: gọi 2 lần liên tiếp chỉ phát thưởng đúng 1 lần
        ages = {str(uid): 30.0 for uid in user_ids}
        s1 = self.pve_db.settle_raid_if_due(rid, account_ages_days=ages, seed=777)
        self.assertIsNotNone(s1)
        self.assertTrue(s1["killed"])
        self.assertGreater(len(s1["payouts"]), 0)

        s2 = self.pve_db.settle_raid_if_due(rid, account_ages_days=ages, seed=777)
        self.assertIsNone(s2, "Chốt thưởng Hung Thú lần 2 phải trả về None (idempotent)")


if __name__ == "__main__":
    unittest.main()
