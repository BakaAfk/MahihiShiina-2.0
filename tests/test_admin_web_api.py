"""Automated HTTP API & security tests for Admin Auth, Config, Logs, and Economy endpoints."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

import config
from dashboard.admin_auth import AdminAuthManager
from dashboard.admin_routes import register_admin_routes
from dashboard.server import security_headers_middleware
from utils.economy_db import EconomyDB
from utils.log_db import LogDB


class _DummyAvatar:
    url = "https://cdn.discordapp.com/embed/avatars/0.png"


class _DummyPermissions:
    def __init__(self, administrator: bool = True):
        self.administrator = administrator


class _DummyMember:
    def __init__(self, uid: int, name: str, admin: bool = True):
        self.id = uid
        self.name = name
        self.display_name = name
        self.bot = False
        self.display_avatar = _DummyAvatar()
        self.guild_permissions = _DummyPermissions(admin)
        self.roles = []


class _DummyGuild:
    def __init__(self, gid: int, members: list[_DummyMember]):
        self.id = gid
        self.name = "Test Guild"
        self.icon = None
        self.members = members
        self.text_channels = []
        self.voice_channels = []
        self.roles = []

    def get_member(self, uid: int):
        for m in self.members:
            if m.id == uid:
                return m
        return None

    def get_channel(self, cid: int):
        return None


class _DummyBot:
    def __init__(self, guild: _DummyGuild):
        self._guild = guild
        self.guilds = [guild]
        self.user = SimpleNamespace(id=1, name="Bot")

    def get_guild(self, gid: int):
        return self._guild

    def get_user(self, uid: int):
        return self._guild.get_member(uid)

    def get_channel(self, cid: int):
        return None


class TestAdminWebAPI(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        config.reset_setting()

        self.admin_member = _DummyMember(111222333, "AdminTester", admin=True)
        self.normal_member = _DummyMember(444555666, "NormalUser", admin=False)
        self.guild = _DummyGuild(config.GUILD_ID, [self.admin_member, self.normal_member])
        self.bot = _DummyBot(self.guild)

        self.log_db = LogDB(Path(self._tmpdir.name) / "logs.db")
        self.eco_db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.auth = AdminAuthManager(self.bot, log_db=self.log_db)

        app = web.Application(middlewares=[security_headers_middleware])
        register_admin_routes(app, self.bot, auth=self.auth, log_db=self.log_db, economy_db=self.eco_db)
        return app

    async def tearDownAsync(self):
        await super().tearDownAsync()
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_runtime)
        config._sync_globals()
        self._tmpdir.cleanup()

    async def test_unauthenticated_blocked_and_security_headers_present(self):
        r1 = await self.client.get("/api/admin/config")
        self.assertEqual(r1.status, 401)
        self.assertEqual(r1.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r1.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("script-src 'self'", r1.headers.get("Content-Security-Policy", ""))

        r2 = await self.client.get("/api/admin/logs")
        self.assertEqual(r2.status, 401)

        r3 = await self.client.get("/api/admin/economy/overview")
        self.assertEqual(r3.status, 401)

    async def test_otp_login_single_use_csrf_and_config_audit_flow(self):
        challenge = self.auth.issue_login_challenge(self.admin_member, is_owner=False)

        # Login with OTP
        resp = await self.client.post("/api/admin/auth/otp", json={"code": challenge["otp_code"]})
        self.assertEqual(resp.status, 200)
        login_data = await resp.json()
        csrf = login_data["csrf_token"]
        self.assertTrue(csrf)

        # Reusing the exact same OTP must fail (single-use)
        reuse = await self.client.post("/api/admin/auth/otp", json={"code": challenge["otp_code"]})
        self.assertEqual(reuse.status, 401)

        # Mutation without CSRF header must return 403
        no_csrf = await self.client.put("/api/admin/config", json={"ECONOMY_CONFIG.daily_base": 600})
        self.assertEqual(no_csrf.status, 403)

        # Mutation WITH valid CSRF header succeeds & records config audit log
        ok_cfg = await self.client.put(
            "/api/admin/config",
            json={"ECONOMY_CONFIG.daily_base": 600},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(ok_cfg.status, 200)
        cfg_data = await ok_cfg.json()
        self.assertEqual(cfg_data["changes_count"], 1)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.daily_base"), 600)

        # Logs endpoint shows the config_update_web entry
        logs_resp = await self.client.get("/api/admin/logs?category=config")
        self.assertEqual(logs_resp.status, 200)
        logs_json = await logs_resp.json()
        actions = [item["action"] for item in logs_json["items"]]
        self.assertIn("config_update_web", actions)

        # CSV export works
        csv_resp = await self.client.get("/api/admin/logs/export?format=csv")
        self.assertEqual(csv_resp.status, 200)
        csv_text = await csv_resp.text()
        self.assertIn("config_update_web", csv_text)

        # Economy adjust & Shop CRUD
        adj = await self.client.post(
            "/api/admin/economy/adjust",
            json={"user_id": str(self.normal_member.id), "action": "give", "amount": 1500, "reason": "Test grant"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(adj.status, 200)
        self.assertEqual(self.eco_db.get_wallet(config.GUILD_ID, self.normal_member.id)["balance"], 1500)

        shop_add = await self.client.post(
            "/api/admin/economy/shop",
            json={"name": "Badge", "price": 500, "item_type": "custom", "stock": 5},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(shop_add.status, 201)
        item_id = (await shop_add.json())["item"]["id"]

        shop_edit = await self.client.patch(
            f"/api/admin/economy/shop/{item_id}",
            json={"price": 20000, "name": "Gô bồ ban", "stock": 8, "max_per_user": 2},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(shop_edit.status, 200)
        edit_data = await shop_edit.json()
        self.assertEqual(edit_data["item"]["price"], 20000)
        self.assertEqual(edit_data["item"]["name"], "Gô bồ ban")
        self.assertEqual(edit_data["item"]["stock"], 8)
        self.assertEqual(edit_data["item"]["max_per_user"], 2)

        shop_del = await self.client.delete(
            f"/api/admin/economy/shop/{item_id}",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(shop_del.status, 200)

        # Logout revokes session
        lo = await self.client.post("/api/admin/logout", headers={"X-CSRF-Token": csrf})
        self.assertEqual(lo.status, 200)
        after_lo = await self.client.get("/api/admin/config")
        self.assertEqual(after_lo.status, 401)

    async def test_magic_link_and_otp_rate_limiting(self):
        challenge = self.auth.issue_login_challenge(self.admin_member, is_owner=False)
        r = await self.client.get(f"/admin/magic?token={challenge['magic_token']}", allow_redirects=False)
        self.assertEqual(r.status, 302)
        self.assertEqual(r.headers["Location"], "/admin")

        # Verify authenticated session via /api/admin/me
        me = await self.client.get("/api/admin/me")
        self.assertTrue((await me.json())["authenticated"])

        # Reusing consumed magic token redirects with error
        r2 = await self.client.get(f"/admin/magic?token={challenge['magic_token']}", allow_redirects=False)
        self.assertEqual(r2.status, 302)
        self.assertIn("invalid_magic", r2.headers["Location"])

        # Rate limiter triggers 429 after 5 failed OTP attempts
        for _ in range(4):
            bad = await self.client.post("/api/admin/auth/otp", json={"code": "000000"})
            self.assertEqual(bad.status, 401)
        blocked = await self.client.post("/api/admin/auth/otp", json={"code": "000000"})
        self.assertEqual(blocked.status, 429)

    async def test_snowflake_ids_preserve_64bit_precision_across_web_json(self):
        challenge = self.auth.issue_login_challenge(self.admin_member, is_owner=False)
        login = await self.client.post("/api/admin/auth/otp", json={"code": challenge["otp_code"]})
        self.assertEqual(login.status, 200)
        csrf = (await login.json())["csrf_token"]

        # 19-digit Snowflake IDs that exceed JS Number.MAX_SAFE_INTEGER (9007199254740991)
        ch_id_a = "1508191540529467402"
        ch_id_b = "1367502522482294794"
        role_id = "1508191540529467999"

        get_res = await self.client.get("/api/admin/config")
        self.assertEqual(get_res.status, 200)
        get_data = await get_res.json()
        # IDs in GET /api/admin/config must be exact strings, never lossy JS numbers
        self.assertIsInstance(get_data["config"]["LOG_CHANNEL_ID"], str)
        self.assertEqual(get_data["config"]["POKETWO_PING_ROLE_ID"], "1508191540529467402")

        put_res = await self.client.put(
            "/api/admin/config",
            json={
                "LOG_CHANNEL_ID": ch_id_a,
                "LOGGING_CONFIG.mod_log_channel_id": ch_id_b,
                "ADMIN_ROLE_IDS": [role_id],
                "ECONOMY_CONFIG.allowed_channel_ids": [ch_id_a],
                "ECONOMY_CONFIG.blocked_channel_ids": [ch_id_b],
                "CASINO_CONFIG.allowed_channel_ids": [ch_id_a, ch_id_b],
                "LOGGING_CONFIG.ignored_channel_ids": [ch_id_b],
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(put_res.status, 200)
        put_data = await put_res.json()
        self.assertEqual(put_data["config"]["LOG_CHANNEL_ID"], ch_id_a)
        self.assertEqual(put_data["config"]["LOGGING_CONFIG"]["mod_log_channel_id"], ch_id_b)
        self.assertEqual(put_data["config"]["ADMIN_ROLE_IDS"], [role_id])
        self.assertEqual(put_data["config"]["ECONOMY_CONFIG"]["allowed_channel_ids"], [ch_id_a])
        self.assertEqual(put_data["config"]["ECONOMY_CONFIG"]["blocked_channel_ids"], [ch_id_b])
        self.assertEqual(put_data["config"]["CASINO_CONFIG"]["allowed_channel_ids"], [ch_id_a, ch_id_b])
        self.assertEqual(put_data["config"]["LOGGING_CONFIG"]["ignored_channel_ids"], [ch_id_b])

        # Verify runtime Python config keeps exact 64-bit ints
        self.assertEqual(config.LOG_CHANNEL_ID, int(ch_id_a))
        self.assertEqual(config.get_nested("LOGGING_CONFIG.mod_log_channel_id"), int(ch_id_b))
        self.assertEqual(config.get_setting("ADMIN_ROLE_IDS"), [int(role_id)])
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.allowed_channel_ids"), [int(ch_id_a)])
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.blocked_channel_ids"), [int(ch_id_b)])
        self.assertEqual(config.get_nested("CASINO_CONFIG.allowed_channel_ids"), [int(ch_id_a), int(ch_id_b)])


if __name__ == "__main__":
    unittest.main()
