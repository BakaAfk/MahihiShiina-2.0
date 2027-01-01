"""Tiện ích giao diện, khóa đồng bộ theo người chơi, kiểm tra kênh/tính năng và cổng Tâm Ma Khảo Nghiệm cho PvE."""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from typing import Any

import disnake

import config
from pve.captcha import (
    CaptchaChallenge,
    create_captcha_challenge,
    should_trigger_captcha,
)
from pve.data import get_game_data
from pve.forge import (
    format_engraving_description,
    format_mythic_refine_description,
    get_endgame_forge_config,
    get_engraving_info,
)
from pve.items import compute_item_main_stats, format_item_label, get_item_display_name
from utils.audit_logger import emit_log
from utils.economy_db import fmt_coins
from utils.pve_db import get_pve_db
from utils.ui import (
    InteractionLike,
    Theme,
    disable_all_buttons,
    format_duration,
    make_embed,
    progress_bar,
    send_error,
    success_embed,
    warning_embed,
)

# Singleton khóa bất đồng bộ và lịch sử hành động theo (guild_id, user_id)
_USER_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}
_ACTION_TIMESTAMPS: dict[tuple[int, int], list[float]] = defaultdict(list)
_ACTIVE_CAPTCHAS: set[tuple[int, int]] = set()

STAT_LABELS: dict[str, str] = {
    "hp": "Sinh Lực",
    "atk": "Công",
    "def": "Thủ",
    "spd": "Tốc",
    "crit": "Bạo Kích",
    "cdmg": "Bạo Thương",
    "atk_pct": "Công",
    "hp_pct": "Sinh Lực",
    "def_pct": "Thủ",
    "pen": "Phá Giáp",
    "ls": "Hấp Huyết",
    "boss_dmg": "Trấn Yêu",
    "dr": "Hộ Thể",
    "ten": "Định Thần",
    "regen": "Hồi Nguyên",
    "mf": "Cơ Duyên",
    "reward_pct": "+SC & Tu Vi PvE",
}


def parse_realm_color(raw: Any, fallback: int = Theme.PRIMARY) -> int:
    """Chuyển đổi màu Cảnh Giới từ chuỗi hex (`#9CA3AF`) hoặc số nguyên sang mã màu int cho disnake.Embed."""
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.startswith("#"):
            cleaned = cleaned[1:]
        elif cleaned.lower().startswith("0x"):
            cleaned = cleaned[2:]
        try:
            return int(cleaned, 16)
        except ValueError:
            return fallback
    return fallback


def _pve_cfg_int(key: str, default: int) -> int:
    pve_cfg = config.get_setting("PVE_CONFIG", {}) or {}
    val = pve_cfg.get(key)
    if val is None:
        return int(default)
    try:
        return int(val)
    except (TypeError, ValueError):
        return int(default)


def get_pve_user_lock(guild_id: int, user_id: int) -> asyncio.Lock:
    key = (int(guild_id), int(user_id))
    lock = _USER_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _USER_LOCKS[key] = lock
    return lock


async def announce_session_raid(
    bot: Any, inter: InteractionLike, session: dict[str, Any]
) -> None:
    raid = session.get("spawned_raid")
    if not raid or inter.guild is None:
        return
    cog = bot.get_cog("PveRaid")
    channel = inter.guild.get_channel(int(raid.get("channel_id") or 0)) or inter.channel
    if cog and channel:
        await cog.announce_spawned_raid(
            inter.guild, channel, raid["id"], triggered_by=inter.author
        )


def hp_bar(cur: int, maximum: int, length: int = 14) -> str:
    pct = (max(0, int(cur)) / max(1, int(maximum))) * 100.0
    return f"`{progress_bar(pct, length)}`"


def check_pve_channel_access(channel: Any) -> str | None:
    """Kiểm tra quyền dùng lệnh Economy + danh sách kênh riêng `PVE_CONFIG.allowed_channel_ids`."""
    eco_err = config.check_economy_channel_access(channel)
    if eco_err:
        return eco_err
    if channel is None:
        return None
    pve_cfg = config.get_setting("PVE_CONFIG", {}) or {}
    allowed = [int(x) for x in (pve_cfg.get("allowed_channel_ids") or []) if x]
    if not allowed:
        return None

    ch_id = int(getattr(channel, "id", 0) or 0)
    parent_id = int(getattr(channel, "parent_id", 0) or 0)
    allowed_set = set(allowed)
    if ch_id not in allowed_set and (not parent_id or parent_id not in allowed_set):
        mentions = ", ".join(f"<#{cid}>" for cid in allowed[:5])
        return f"Lệnh Trấn Yêu Tháp chỉ được phép dùng tại các kênh: {mentions}."
    return None


async def ensure_pve_access(
    inter: disnake.ApplicationCommandInteraction,
    *,
    check_channel: bool = True,
    check_jail: bool = True,
) -> bool:
    """Kiểm tra bật/tắt feature, kênh hợp lệ và trạng thái Tẩu Hỏa Nhập Ma."""
    if inter.guild is None:
        await send_error(inter, "Lệnh Trấn Yêu Tháp chỉ hoạt động trong server.")
        return False
    if not config.is_feature_enabled("economy", True) or not config.is_feature_enabled(
        "pve_tower", True
    ):
        await send_error(
            inter,
            "Hệ thống **Trấn Yêu Tháp** hiện đang tạm đóng để bảo trì.",
            title="Tính năng đang tắt",
        )
        return False
    if check_channel:
        ch_err = check_pve_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn")
            return False

    if check_jail:
        key = (inter.guild.id, inter.author.id)
        if key in _ACTIVE_CAPTCHAS:
            await send_error(
                inter,
                "Bạn đang có một **Tâm Ma Khảo Nghiệm** chưa hoàn thành! Hãy trả lời câu hỏi Tâm Ma trước.",
                title="Tâm Ma Cản Đạo",
            )
            return False

        pve_db = get_pve_db()
        jail_until = await asyncio.to_thread(
            pve_db.get_jail_until, inter.guild.id, inter.author.id
        )
        now = int(time.time())
        if jail_until > now:
            rem = format_duration(jail_until - now)
            await send_error(
                inter,
                f"Bạn đang rơi vào trạng thái **Tẩu Hỏa Nhập Ma**, cần tĩnh tâm thêm **{rem}** (<t:{jail_until}:R>).",
                title="Tẩu Hỏa Nhập Ma",
            )
            return False

    return True


class TamMaCaptchaView(disnake.ui.View):
    """Bảng 5 nút nhận diện binh khí để hóa giải Tâm Ma Khảo Nghiệm (60 giây, tối đa 3 lần chọn)."""

    def __init__(self, author_id: int, challenge: CaptchaChallenge):
        super().__init__(timeout=60.0)
        self.author_id = author_id
        self.challenge = challenge
        self.attempts = 0
        self.passed: bool | None = None
        self.done_event = asyncio.Event()
        self.message: disnake.Message | None = None

        for idx, (opt_id, opt_label) in enumerate(challenge.options):
            btn = disnake.ui.Button(
                label=opt_label,
                style=disnake.ButtonStyle.secondary,
                custom_id=f"pve:captcha:{author_id}:{idx}",
                row=0 if idx < 3 else 1,
            )
            btn.callback = self._make_cb(opt_id)
            self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải khảo nghiệm của bạn",
                    "Tâm ma của ai người nấy tự độ!",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def _make_cb(self, chosen_id: str):
        async def _cb(interaction: disnake.MessageInteraction):
            if self.passed is not None:
                return
            if chosen_id == self.challenge.correct_id:
                self.passed = True
                disable_all_buttons(self)
                await interaction.response.edit_message(
                    embed=success_embed(
                        "Đạo Tâm Kiên Định!",
                        "Bạn đã nhận diện chính xác binh khí, phá tan Tâm Ma và nhận thưởng **+1 Huyền Thiết**!",
                    ),
                    view=self,
                )
                self.done_event.set()
                self.stop()
                return

            self.attempts += 1
            if self.attempts >= 3:
                self.passed = False
                disable_all_buttons(self)
                await interaction.response.edit_message(
                    embed=warning_embed(
                        "Tẩu Hỏa Nhập Ma!",
                        "Bạn đã chọn sai 3 lần liên tiếp trước Tâm Ma và rơi vào trạng thái Tẩu Hỏa Nhập Ma.",
                    ),
                    view=self,
                )
                self.done_event.set()
                self.stop()
            else:
                left = 3 - self.attempts
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Chưa chính xác",
                        f"Đạo tâm dao động! Bạn còn **{left}** lần chọn.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )

        return _cb

    async def on_timeout(self) -> None:
        if self.passed is None:
            self.passed = False
            disable_all_buttons(self)
            if self.message is not None:
                try:
                    await self.message.edit(
                        embed=warning_embed(
                            "Hết Thời Gian Tâm Ma!",
                            "Bạn đã không hoàn thành Tâm Ma Khảo Nghiệm trong 60 giây và rơi vào trạng thái Tẩu Hỏa Nhập Ma.",
                        ),
                        view=self,
                    )
                except disnake.HTTPException:
                    pass
            self.done_event.set()


async def record_and_gate_captcha(
    inter: disnake.ApplicationCommandInteraction,
    bot: disnake.Client,
    *,
    is_hunt: bool = False,
    ephemeral: bool = False,
) -> bool:
    """Ghi nhận nhịp lệnh PvE và kích hoạt Tâm Ma Khảo Nghiệm nếu phát hiện dấu hiệu auto/macro.

    Trả về `True` nếu được phép tiếp tục thực thi lệnh, `False` nếu trượt khảo nghiệm.
    """
    gid, uid = inter.guild.id, inter.author.id
    key = (gid, uid)
    now = time.time()
    hist = _ACTION_TIMESTAMPS[key]
    hist.append(now)
    # Giữ tối đa các mốc trong 1 giờ gần nhất
    cutoff = now - 3600.0
    while len(hist) > 25 and hist[0] < cutoff:
        hist.pop(0)

    rng = random.Random(random.SystemRandom().getrandbits(64))
    triggered, reason = should_trigger_captcha(
        hist,
        now,
        rng,
        is_hunt=is_hunt,
        actions_per_hour_limit=_pve_cfg_int("captcha_actions_per_hour", 60),
        random_one_in=_pve_cfg_int("captcha_random_one_in", 150),
    )
    if not triggered:
        return True

    # Xóa lịch sử nhịp đều sau khi đã bật khảo nghiệm để không lặp vô tận ngay câu kế tiếp
    hist.clear()
    challenge = create_captcha_challenge(rng)
    view = TamMaCaptchaView(uid, challenge)
    _ACTIVE_CAPTCHAS.add(key)
    try:
        embed = warning_embed(
            "Tâm Ma Khảo Nghiệm", challenge.prompt, requester=inter.author
        )
        if inter.response.is_done():
            try:
                view.message = await inter.followup.send(
                    embed=embed, view=view, ephemeral=ephemeral, wait=True
                )
            except TypeError:
                await inter.followup.send(embed=embed, view=view, ephemeral=ephemeral)
        else:
            await inter.response.send_message(
                embed=embed, view=view, ephemeral=ephemeral
            )
            try:
                view.message = await inter.original_response()
            except (disnake.HTTPException, AttributeError):
                view.message = None

        await view.done_event.wait()
        pve_db = get_pve_db()
        if view.passed:
            await asyncio.to_thread(pve_db.record_captcha_pass, gid, uid)
            return True

        jail_until, strikes, alert_admin = await asyncio.to_thread(
            pve_db.record_captcha_fail, gid, uid
        )
        await emit_log(
            bot,
            guild_id=gid,
            category="economy",
            action="pve_tau_hoa_nhap_ma",
            level="warn" if alert_admin else "info",
            actor=inter.author,
            channel=inter.channel,
            title="Tu Sĩ Tẩu Hỏa Nhập Ma (Trượt Tâm Ma Khảo Nghiệm)",
            summary=(
                f"{inter.author.display_name} trượt Tâm Ma Khảo Nghiệm (lý do: `{reason}`, lần vi phạm 24h: #{strikes}). "
                f"Khóa lệnh PvE đến <t:{jail_until}:F>."
            ),
            details={"reason": reason, "strikes": strikes, "jail_until": jail_until},
        )
        return False
    finally:
        _ACTIVE_CAPTCHAS.discard(key)


def format_item_detail_embed(
    item: dict[str, Any],
    *,
    school_id: str | None = None,
    requester: disnake.abc.User | None = None,
    equipped_in_slot: dict[str, Any] | None = None,
) -> disnake.Embed:
    """Tạo Embed chi tiết của 1 Pháp Bảo (chỉ số chính, phẩm chất, affix, Binh Khí Kỹ, Set, Dòng Truyền Thuyết/Thiên Ấn)."""
    gd = get_game_data()
    rarity = str(item["rarity"])
    rcfg = gd.rarities[rarity]
    slot = str(item["slot"])
    slot_cfg = gd.slots[slot]
    base_type = str(item.get("base_type") or slot)

    mains = compute_item_main_stats(
        item, school_id=school_id, apply_weapon_bonuses=True
    )
    main_parts: list[str] = []
    for sk, sv in mains.items():
        unit = "%" if sk in ("crit", "cdmg") else ""
        val_txt = f"{sv:.1f}{unit}" if sk in ("crit", "cdmg") else f"{round(sv):,}"
        main_parts.append(f"**{STAT_LABELS.get(sk, sk)}:** `{val_txt}`")

    q_pct = round(float(item.get("quality", 0.5)) * 100)
    enh = int(item.get("enhance", 0) or 0)
    max_enh = int(rcfg["max_enhance"])
    ref = max(0, int(item.get("refine_level", 0) or 0))
    ref_badge = f" [R{ref + 1}]" if ref > 0 else ""

    type_line = slot_cfg["name"]
    skill_block: str | None = None
    if slot == "weapon" and base_type in gd.weapons:
        w = gd.weapons[base_type]
        fam_sch = gd.schools[w["family"]]
        two_txt = " • **Song Thủ (+12% Công)**" if w.get("two_handed") else ""
        aff_txt = " • **Sở trường (+8% Công)**" if school_id == w["family"] else ""
        type_line = f"Vũ Khí Chính — {w['name']} ({fam_sch['name']}){two_txt}{aff_txt}"
        sk_cfg = w["skill"]
        eff_cd = max(1, int(sk_cfg["cd"]) - (1 if w.get("two_handed") else 0))
        skill_block = (
            f"**{sk_cfg['name']}** *(Hồi {eff_cd} lượt)* — {sk_cfg['description']}"
        )
    elif slot == "offhand" and base_type in gd.offhands:
        o = gd.offhands[base_type]
        type_line = f"Vũ Khí Phụ — {o['name']}"
        sk_cfg = o["skill"]
        skill_block = f"**{sk_cfg['name']}** *(Hồi {sk_cfg['cd']} lượt)* — {sk_cfg['description']}"

    ref_line_note = f" • Tinh Luyện: **Bậc {ref + 1}/5**" if rarity == "do" else ""
    desc_lines = [
        f"Mã ID: `{str(item['id'])[:8]}` *(đầy đủ: `{item['id']}`)*",
        f"Vị trí: **{type_line}**",
        f"Cấp vật phẩm: **iLv {item['ilv']}** • Phẩm Chất: **{q_pct}%** • Cường Hóa: **+{enh}/{max_enh}**{ref_line_note}",
        "Trạng thái: "
        + ("**Đang trang bị** " if item.get("equipped") else "Trong kho ")
        + ("• **Đã khóa**" if item.get("locked") else ""),
    ]

    embed = make_embed(
        title=f"{rcfg['emoji']} [{rcfg['name']}] {get_item_display_name(item)}"
        + (f" +{enh}" if enh > 0 else "")
        + ref_badge,
        description="\n".join(desc_lines),
        color=int(rcfg["color"]),
        requester=requester,
    )
    embed.add_field(
        name="Chỉ số chính", value=" • ".join(main_parts) or "—", inline=False
    )

    if equipped_in_slot is not None and str(equipped_in_slot.get("id")) != str(
        item.get("id")
    ):
        eq_mains = compute_item_main_stats(
            equipped_in_slot, school_id=school_id, apply_weapon_bonuses=True
        )
        all_keys = list(dict.fromkeys([*mains.keys(), *eq_mains.keys()]))
        diff_parts: list[str] = []
        for sk in all_keys:
            cur_v = float(mains.get(sk, 0.0))
            eq_v = float(eq_mains.get(sk, 0.0))
            delta = cur_v - eq_v
            lbl = STAT_LABELS.get(sk, sk)
            if sk in ("crit", "cdmg"):
                sign = "+" if delta > 0 else ""
                diff_parts.append(
                    f"**{lbl}:** `{sign}{delta:.1f}%`"
                    if abs(delta) >= 0.05
                    else f"**{lbl}:** `=0`"
                )
            else:
                d_int = round(cur_v) - round(eq_v)
                sign = "+" if d_int > 0 else ""
                diff_parts.append(
                    f"**{lbl}:** `{sign}{d_int:,}`"
                    if d_int != 0
                    else f"**{lbl}:** `=0`"
                )
        embed.add_field(
            name="So sánh với món đang mặc cùng ô",
            value=f"Đang mặc: {format_item_label(equipped_in_slot, include_short_id=True)} *(iLv {equipped_in_slot['ilv']})*\n"
            + (" • ".join(diff_parts) or "—"),
            inline=False,
        )

    affixes = item.get("affixes") or []
    if affixes:
        aff_lines: list[str] = []
        for idx, aff in enumerate(affixes, start=1):
            aid = str(aff["id"])
            acfg = gd.affixes.get(aid, {})
            bounds = (acfg.get("ranges") or {}).get(rarity, [0, 0])
            unit = acfg.get("unit", "")
            fixed_tag = " *(Cố định Set)*" if aff.get("fixed") else ""
            aff_lines.append(
                f"`#{idx}` **{acfg.get('name', aid)}:** `+{aff['val']}{unit}` *(khoảng {bounds[0]}–{bounds[1]}{unit})*{fixed_tag}"
            )
        embed.add_field(
            name="Dòng chỉ số (Affix)", value="\n".join(aff_lines), inline=False
        )

    if skill_block:
        embed.add_field(name="Kỹ năng Binh Khí", value=skill_block, inline=False)

    eng = item.get("engraving")
    if isinstance(eng, dict) and eng.get("id"):
        eng_info = get_engraving_info(eng)
        if eng_info is not None:
            lo, hi = eng_info["range"][0], eng_info["range"][1]
            unit = eng_info.get("unit", "")
            val = eng.get("val", 0)
            val_disp = f"{val:g}" if isinstance(val, float) else str(val)
            embed.add_field(
                name=f"Linh Văn — {eng_info['name']}",
                value=(
                    f"**{eng_info['name']}** (`+{val_disp}{unit}`, khoảng {lo}–{hi}{unit})\n"
                    f"{format_engraving_description(eng)}"
                ),
                inline=False,
            )

    uid = item.get("unique_id")
    if uid and uid in gd.uniques:
        ucfg = gd.uniques[uid]
        if rarity == "do":
            header = f"Thiên Ấn (Đỏ) — Tinh Luyện Bậc {ref + 1}/5"
            eff_desc = format_mythic_refine_description(str(uid), ref)
        else:
            header = "Dòng Truyền Thuyết (Cam)"
            eff_desc = str(ucfg["description"])
        embed.add_field(
            name=header,
            value=f"**{ucfg['effect_name']}** — {eff_desc}",
            inline=False,
        )

    sid = item.get("set_id")
    if sid and sid in gd.sets:
        scfg = gd.sets[sid]
        embed.add_field(
            name=f"Bộ Trang Phục: {scfg['name']}",
            value=f"• **2 món:** {scfg['bonus_2']['description']}\n• **4 món:** {scfg['bonus_4']['description']}",
            inline=False,
        )

    if int(item.get("pity_level", 0)) > 0 and float(item.get("pity_bonus", 0.0)) > 0:
        embed.set_footer(
            text=f"Thiên Công Tích Lũy ở +{item['pity_level']}: +{item['pity_bonus']:.1f}% • Tẩy Luyện: {item.get('reroll_count', 0)} lần"
        )
    return embed


def build_character_profile_embed(
    member: disnake.abc.User,
    char_state: dict[str, Any],
    *,
    detailed: bool = False,
    requester: disnake.abc.User | None = None,
) -> disnake.Embed:
    """Tạo Embed Hồ Sơ Tu Sĩ `/pve nhanvat` đúng chuẩn GDD §10.2 & V22 §5.1."""
    gd = get_game_data()
    prog = char_state["level_progress"]
    realm = char_state["realm"]
    stats = char_state["stats"]
    sch_id = char_state["school_id"]
    sch = gd.schools.get(sch_id) if sch_id else None
    sch_txt = sch["name"] if sch else "Chưa nhập môn"

    stamina = char_state["stamina"]
    st_max = char_state["stamina_max"]
    full_note = (
        "đã đầy"
        if char_state["seconds_to_full"] <= 0
        else f"đầy sau {format_duration(char_state['seconds_to_full'])}"
    )

    cap_note = (
        f"(trần {realm['name']})"
        if prog.is_realm_capped
        else f"(trần {realm['name']}: {prog.realm_cap})"
    )
    bar = f"`{progress_bar(prog.progress_pct, 14)}` {prog.progress_pct:.1f}%"
    next_note = (
        "Đạt trần Cảnh Giới — dùng `/dotpha`"
        if prog.is_realm_capped
        else ("Cấp tối đa" if prog.level >= 50 else f"→ Cấp {prog.level + 1}")
    )

    # Danh hiệu đang hiệu lực
    now = int(time.time())
    active_titles: list[str] = []
    for tid, tmeta in (char_state.get("titles") or {}).items():
        exp_ts = int((tmeta or {}).get("expires_at", 0))
        if exp_ts == 0 or exp_ts > now:
            meta_name = (tmeta or {}).get("name")
            if meta_name:
                label = str(meta_name)
            elif tid == "do_long_gia":
                label = "Đồ Long Giả"
            elif tid == "tram_yeu_gia":
                label = "Trảm Yêu Giả"
            elif tid == "cam_dia_chien_tu":
                label = "Cấm Địa Chiến Tu"
            else:
                label = str(tid)
            active_titles.append(f"「{label}」")
    title_str = (" • " + " ".join(active_titles)) if active_titles else ""

    realm_badge = str(realm.get("badge") or "").strip()
    realm_prefix = f"{realm_badge} " if realm_badge else ""
    header_lines = [
        f"Cảnh giới: {realm_prefix}**{realm['name']}** • Lưu Phái: **{sch_txt}**{title_str}",
        f"Cấp **{prog.level}** / {prog.realm_cap} {cap_note}",
        f"{bar} {next_note}",
        f"Linh Lực: **{stamina}/{st_max}** *({full_note})*",
    ]

    embed = make_embed(
        title=f"Hồ Sơ Tu Sĩ — {member.display_name}",
        description="\n".join(header_lines),
        color=parse_realm_color(realm.get("color")),
        thumbnail=member.display_avatar.url,
        footer=f"Bảo hiểm Cam: {char_state['cam_pity']}/80 • Ví: {fmt_coins(char_state['wallet_balance'])}",
        requester=requester,
    )

    stat_lines = [
        f"Sinh Lực **{stats.hp:,}** • Công **{stats.atk:,}** • Thủ **{stats.def_:,}** • Tốc **{stats.spd}**",
        f"Bạo Kích **{stats.crit:.1f}%** • Bạo Thương **{stats.cdmg:.1f}%** • Chiến Lực **{stats.combat_power:,}**",
    ]
    if detailed:
        stat_lines.append(
            f"Phá Giáp **{stats.pen:.1f}%** • Hấp Huyết **{stats.ls:.1f}%** • Trấn Yêu **{stats.boss_dmg:.1f}%**"
        )
        stat_lines.append(
            f"Hộ Thể **{stats.dr:.1f}%** • Định Thần **{stats.ten:.1f}%** • Hồi Nguyên **{stats.regen:.1f}%** • Cơ Duyên **{stats.mf:.1f}%**"
        )
        if sch:
            sig = sch["signature"]
            stat_lines.append(f"Thần Thông: **{sig['name']}** — {sig['description']}")
        eng_codes = list(getattr(stats, "engraving_codes", None) or [])
        eng_vals = dict(getattr(stats, "engraving_vals", None) or {})
        if eng_codes:
            ef_engs = get_endgame_forge_config().get("engravings") or {}
            eng_tags: list[str] = []
            for eid in eng_codes:
                ec = ef_engs.get(eid)
                if ec:
                    v = eng_vals.get(eid, 0)
                    v_str = f"{v:g}" if isinstance(v, float) else str(v)
                    eng_tags.append(f"{ec['name']} (+{v_str}{ec.get('unit', '')})")
            if eng_tags:
                stat_lines.append("Linh Văn: " + ", ".join(eng_tags))
    embed.add_field(
        name="1. Chỉ số chiến đấu", value="\n".join(stat_lines), inline=False
    )

    by_slot = {str(it["slot"]): it for it in char_state["equipped"]}
    eq_lines: list[str] = []
    for slot_id in gd.items_base["slot_order"]:
        slot_name = gd.slots[slot_id]["name"]
        it = by_slot.get(slot_id)
        if slot_id == "offhand" and stats.two_handed:
            eq_lines.append(f"`{slot_name:<12}` *(Khóa bởi vũ khí Song Thủ)*")
        elif it is None:
            eq_lines.append(f"`{slot_name:<12}` *(Trống)*")
        else:
            set_note = ""
            if it.get("set_id") and it["set_id"] in stats.set_counts:
                set_note = f" *(Set {stats.set_counts[it['set_id']]}/4)*"
            eq_lines.append(
                f"`{slot_name:<12}` {format_item_label(it, include_short_id=True)}{set_note}"
            )
    embed.add_field(
        name=f"2. Pháp Bảo ({char_state['inv_count']}/{char_state['inv_cap']} kho)",
        value="\n".join(eq_lines),
        inline=False,
    )

    z_id = ((char_state["tower_floor"] - 1) // 10) + 1
    z_cfg = gd.zones[z_id]
    linh_van_thach = int(char_state.get("linh_van_thach", 0) or 0)
    res_lines = [
        f"**{z_cfg['name']}** — Tầng **{char_state['tower_floor']}/50** (Thắng tầng: {char_state['floor_wins']}/3)",
        f"Huyền Thiết: **{char_state['huyen_thiet']:,}** • Linh Trần: **{char_state['linh_tran']:,}** • Cống Hiến: **{char_state['cong_hien']:,}**",
        f"Thức ăn nhỏ: **{char_state.get('pet_food_small', 0)}** • Linh quả lớn: **{char_state.get('pet_food_large', 0)}**",
        f"Hạt Giống Ký Ức: **{char_state.get('hat_giong_ky_uc', 0):,}** • Linh Văn Thạch: **{linh_van_thach:,}** • Mảnh Thiên Đạo: **{char_state['manh_thien_dao']}/15**",
        f"Hồi Linh Đan: **{char_state['hoi_linh_dan']}** • Hộ Phù: **{char_state['ho_phu']}**",
    ]
    chests_total = int(char_state.get("chests_total", 0) or 0)
    if chests_total > 0:
        res_lines.append(
            f"Bảo Rương chưa mở: **{chests_total}** *(dùng `/pve tui` để khai ấn)*"
        )
    embed.add_field(
        name="3. Trấn Yêu Tháp & Tài nguyên", value="\n".join(res_lines), inline=False
    )
    return embed


def format_auto_equip_change_lines(
    changes: list[dict[str, Any]],
    *,
    include_short_id: bool = True,
) -> list[str]:
    """Định dạng danh sách chi tiết từng ô Pháp Bảo đã đổi (`món cũ → món mới`) khi tự động mặc."""
    gd = get_game_data()
    lines: list[str] = []
    for chg in changes:
        s_name = gd.slots[chg["slot"]]["name"]
        old_it = chg.get("old_item")
        new_it = chg.get("new_item")
        if new_it is None and old_it is not None:
            lines.append(
                f"• `{s_name:<12}` Tháo {format_item_label(old_it, include_short_id=include_short_id)} "
                f"*(iLv {old_it['ilv']})* *(chuyển sang Song Thủ)*"
            )
        elif old_it is None and new_it is not None:
            lines.append(
                f"• `{s_name:<12}` *(Trống)* → {format_item_label(new_it, include_short_id=include_short_id)} "
                f"*(iLv {new_it['ilv']})*"
            )
        elif old_it is not None and new_it is not None:
            lines.append(
                f"• `{s_name:<12}` {format_item_label(old_it, include_short_id=include_short_id)} *(iLv {old_it['ilv']})* "
                f"→ {format_item_label(new_it, include_short_id=include_short_id)} *(iLv {new_it['ilv']})*"
            )
    return lines


def format_auto_equip_drop_tag(item: dict[str, Any]) -> str:
    """Nhãn `[Đã tự mặc]` kèm chi tiết đổi từ món cũ nào sang món mới khi tự mặc lúc nhặt đồ / mở rương."""
    if not item.get("auto_equipped"):
        return ""
    prev = item.get("auto_equipped_from")
    un_off = item.get("auto_unequipped_offhand")
    off_note = f"; tháo {format_item_label(un_off)}" if un_off is not None else ""
    new_lbl = f"{format_item_label(item)} (iLv {item['ilv']})"
    if prev is not None:
        old_lbl = f"{format_item_label(prev)} (iLv {prev['ilv']})"
        return f" **[Đã tự mặc]** *(đổi {old_lbl} → {new_lbl}{off_note})*"
    return f" **[Đã tự mặc]** *(ô trống → {new_lbl}{off_note})*"


async def autocomplete_user_items(
    inter: disnake.ApplicationCommandInteraction,
    user_input: str,
    *,
    only_unequipped: bool = False,
    allowed_slots: set[str] | None = None,
) -> dict[str, str]:
    """Autocomplete mã ID ngắn 6 ký tự kèm tên Pháp Bảo cho nhóm lệnh `/phapbao`."""
    if inter.guild is None:
        return {}
    pve_db = get_pve_db()
    items = await asyncio.to_thread(pve_db.list_items, inter.guild.id, inter.author.id)
    q = (user_input or "").strip().lower()
    gd = get_game_data()

    choices: dict[str, str] = {}
    for it in items:
        if only_unequipped and it.get("equipped"):
            continue
        if allowed_slots and it["slot"] not in allowed_slots:
            continue
        short_id = str(it["id"])[:6]
        rcfg = gd.rarities[it["rarity"]]
        name = get_item_display_name(it)
        enh = f" +{it['enhance']}" if int(it.get("enhance", 0) or 0) > 0 else ""
        ref = max(0, int(it.get("refine_level", 0) or 0))
        ref_tag = f" [R{ref + 1}]" if ref > 0 else ""
        eq_tag = "[Mặc] " if it.get("equipped") else ""
        label = f"{eq_tag}[{short_id}] [{rcfg['name']}] {name}{enh}{ref_tag} (iLv{it['ilv']})"[
            :100
        ]
        if q and (q not in short_id.lower()) and (q not in label.lower()):
            continue
        choices[label] = short_id
        if len(choices) >= 25:
            break
    return choices
