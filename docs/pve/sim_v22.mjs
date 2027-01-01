// Mô phỏng v2.2: chiến đấu theo trang bị (Chủ Khí + Phụ Khí) + 1 Bản Mệnh Thần Thông theo Lưu Phái.
// Chạy: node sim_v22.mjs
const R = (a, b) => a + Math.random() * (b - a);
const round = Math.round;

// ---------- Hồ sơ trang bị kỳ vọng (giống v1) ----------
function gearProfile(L) {
  const z = Math.min(4, Math.floor((L - 1) / 10));
  return {
    r: [1.05, 1.15, 1.3, 1.4, 1.55][z],
    e: [2, 4, 6, 8, 10][z],
    atkP: [0, 5, 10, 15, 20][z],
    hpP: [0, 5, 10, 15, 20][z],
    crit: [0, 2, 4, 6, 8][z],
    cdmg: [0, 5, 10, 15, 20][z],
  };
}

// ---------- Chủ Khí ----------
// skill: {cd, hits:[hệ số...], pen, heal(%dmg), atkDown, stun, sure crit cond...}
const WEAPONS = {
  truong_kiem: { fam: "kiem_tu", mult: 1.0, spd: 0, crit: 3, skill: { cd: 3, hits: [1.8] } },
  trong_kiem: {
    fam: "kiem_tu",
    mult: 1.0,
    spd: -6,
    cdmg: 10,
    two: true,
    skill: { cd: 4, hits: [2.4], pen: 0.2 },
  },
  song_kiem: {
    fam: "kiem_tu",
    mult: 0.9,
    spd: 8,
    crit: 5,
    skill: { cd: 3, hits: [0.48, 0.48, 0.48, 0.48] },
  },
  quyen_sao: {
    fam: "vo_phu",
    mult: 0.9,
    spd: 6,
    doubleBasic: true,
    skill: { cd: 3, hits: [0.65, 0.65, 0.65] },
  },
  truong_con: { fam: "vo_phu", mult: 0.98, spd: 0, skill: { cd: 4, hits: [1.7], atkDown: 0.2 } },
  song_chuy: {
    fam: "vo_phu",
    mult: 1.0,
    spd: -8,
    two: true,
    skill: { cd: 3, hits: [2.3], stun: 0.2 },
  },
  truong_thuong: {
    fam: "binh_gia",
    mult: 1.0,
    spd: 0,
    pen: 0.06,
    two: true,
    skill: { cd: 3, hits: [2.0], pen: 0.4 },
  },
  dai_dao: {
    fam: "binh_gia",
    mult: 1.08,
    spd: 0,
    ls: 0.04,
    skill: { cd: 4, hits: [2.2], heal: 0.3 },
  },
  cuong_cung: {
    fam: "binh_gia",
    mult: 1.0,
    spd: 0,
    crit: 5,
    two: true,
    skill: { cd: 3, hits: [2.3] },
  },
  phu_but: {
    fam: "phu_luc",
    mult: 0.95,
    spd: 0,
    skillDmg: 0.08,
    skill: { cd: 4, hits: [2.2], pen: 0.25 },
  },
  phat_tran: {
    fam: "phu_luc",
    mult: 0.95,
    spd: 0,
    skill: { cd: 4, hits: [2.0], spdDown: 20, cleanse: true },
  },
  gioi_xich: { fam: "nho_gia", mult: 1.0, spd: 0, skill: { cd: 4, hits: [2.0], atkDown: 0.15 } },
  chiet_phien: {
    fam: "nho_gia",
    mult: 0.95,
    spd: 6,
    skill: { cd: 4, hits: [0.6, 0.6, 0.6], spdDown: 15 },
  },
  co_cam: {
    fam: "nho_gia",
    mult: 0.92,
    spd: 0,
    two: true,
    skill: { cd: 4, hits: [1.4], pen: 1.0, healPct: 0.12 },
  },
  co_quan_no: {
    fam: "mac_gia",
    mult: 0.95,
    spd: 4,
    skill: { cd: 4, hits: [0.45, 0.45, 0.45, 0.45, 0.45] },
  },
  phi_trao: { fam: "mac_gia", mult: 0.95, spd: 0, skill: { cd: 3, hits: [1.8], gaugePull: 200 } },
};
// ---------- Phụ Khí ----------
const OFFHANDS = {
  ho_thuan: { cd: 5, type: "shield", val: 0.28 },
  ho_lo: { cd: 5, type: "heal", val: 0.18, atkUp: 0.15 },
  phu_hap: { cd: 4, type: "dmg", hits: [0.5, 0.5, 0.5], burn: 0.15 },
  phap_an: { cd: 5, type: "stun", hits: [1.2], stun: 0.4 },
  bat_quai: { cd: 5, type: "reflect", val: 0.5 },
  linh_dang: { cd: 4, type: "debuff", atkDown: 0.2, spdDown: 15, hits: [1.0] },
  khoi_loi_ti: { cd: 6, type: "puppet" },
  nhu_y: { cd: 5, type: "cleanse" },
};

const CLASSES = ["kiem_tu", "vo_phu", "phu_luc", "nho_gia", "binh_gia", "mac_gia"];
const TILT = {
  kiem_tu: { crit: 5, cdmg: 10 },
  vo_phu: { hpP: 8 },
  phu_luc: { atkP: 6 },
  nho_gia: {},
  binh_gia: { defP: 8, hpP: 6 },
  mac_gia: {},
};

function player(L, cls, wId, oId, g = gearProfile(L)) {
  const w = WEAPONS[wId];
  const I = Math.max(1, L - 2),
    m = g.r * (1 + 0.04 * g.e);
  const aff = w.fam === cls ? 1.08 : 1.0;
  const two = w.two ? 1.12 : 1.0;
  const t = TILT[cls];
  const gAtk = (5 + 1.5 * I) * m * w.mult * aff * two + (2 + 0.5 * I) * m;
  const gHp = (20 + 6 * I) * m + (10 + 3 * I) * m + (15 + 4 * I) * m;
  const offDef = w.two ? 0 : (2 + 0.6 * I) * m;
  const gDef = (3 + 1.2 * I) * m + (1 + 0.4 * I) * m + offDef;
  const gSpd = (4 + 0.2 * I) * m;
  return {
    cls,
    lv: L,
    w,
    wId,
    off: w.two ? null : OFFHANDS[oId],
    oId,
    hp: round((100 + 20 * (L - 1) + gHp) * (1 + g.hpP / 100) * (1 + (t.hpP || 0) / 100)),
    atk: round((10 + 2 * (L - 1) + gAtk) * (1 + g.atkP / 100) * (1 + (t.atkP || 0) / 100)),
    def: round((5 + (L - 1) + gDef) * (1 + (t.defP || 0) / 100)),
    spd: round(100 + (w.spd || 0) + gSpd),
    crit: Math.min(75, 5 + (2 + 0.06 * I) * m + g.crit + (w.crit || 0) + (t.crit || 0)),
    cdmg: 150 + (5 + 0.3 * I) * m + g.cdmg + (w.cdmg || 0) + (t.cdmg || 0),
    pen: w.pen || 0,
    ls: w.ls || 0,
    skillDmg: w.skillDmg || 0,
  };
}

function hit(att, def, mult, { pen = 0, forceCrit = false, isSkill = false } = {}) {
  const d = def.def * (1 - Math.min(1, pen + (att.pen || 0))) * (1 - (def.defDown || 0));
  const mit = d / (d + 100 + 10 * att.lv);
  const crit = forceCrit || Math.random() * 100 < att.crit;
  let dmg =
    att.atk *
    (1 + (att.atkUp || 0) + (att.stackAtk || 0)) *
    (1 - (att.atkDown || 0)) *
    mult *
    (1 - mit) *
    (crit ? att.cdmg / 100 : 1) *
    R(0.95, 1.05);
  if (isSkill) dmg *= 1 + (att.skillDmg || 0);
  if (def.dr) dmg *= 1 - def.dr;
  if (def.amp) dmg *= 1 + def.amp;
  return { dmg, crit };
}

function fight(pb, bb, opt = {}) {
  const p = {
    ...pb,
    cur: pb.hp,
    gauge: 0,
    cd: { w: 0, o: 0, c: 0 },
    shield: 0,
    drT: 0,
    pots: 3,
    first: true,
    stacks: 0,
    atkUpT: 0,
    reflectT: 0,
    guard: false,
    talis: { loi: 1, kim: 1, cam: 1 },
    talisCd: 0,
    giapT: 0,
  };
  const b = {
    ...bb,
    cur: bb.hp,
    gauge: 0,
    acts: 0,
    dots: [],
    stunImm: 0,
    stunned: false,
    atkDownT: 0,
    spdDownT: 0,
    defDownT: 0,
    noHealT: 0,
  };
  let pup = null; // khôi lỗi
  if (p.cls === "mac_gia")
    pup = { hp: p.hp * 0.4, cur: p.hp * 0.4, atkF: 0.55, share: 0.3, fortT: 0 };
  let pt = 0,
    swordBoostT = 0;
  const applyDmgToBoss = (d) => {
    b.cur -= d;
    if (p.ls) p.cur = Math.min(p.hp, p.cur + d * p.ls);
  };
  const doHits = (hits, o = {}) => {
    let tot = 0;
    for (const h of hits) {
      const r = hit(p, b, h, { ...o, isSkill: true });
      tot += r.dmg;
      if (r.crit) onCrit();
    }
    return tot;
  };
  const onCrit = () => {
    if (p.cls === "kiem_tu") p.cur = Math.min(p.hp, p.cur + p.hp * 0.03);
  };
  const tryStun = (ch) => {
    if (b.stunImm <= 0 && Math.random() < ch) {
      b.stunned = true;
      b.stunImm = 3;
    }
  };
  while (true) {
    p.gauge += p.spd;
    b.gauge += b.spd * (b.spdDownT > 0 ? 0.8 : 1);
    while (p.gauge >= 1000 || b.gauge >= 1000) {
      if (p.gauge >= b.gauge) {
        p.gauge -= 1000;
        pt++;
        if (pt > 30) return { win: false, t: pt };
        // đầu lượt
        if (p.cls === "nho_gia") p.cur = Math.min(p.hp, p.cur + p.hp * 0.02);
        b.dots = b.dots.filter((d) => {
          b.cur -= d.v;
          return --d.t > 0;
        });
        for (const k of ["atkDownT", "spdDownT", "defDownT", "noHealT"]) if (b[k] > 0) b[k]--;
        b.atkDown = b.atkDownT > 0 ? b.atkDownVal : 0;
        b.defDown = b.defDownT > 0 ? b.defDownVal : 0;
        if (p.drT > 0) p.drT--;
        p.dr = p.drT > 0 ? p.drVal : 0;
        if (p.atkUpT > 0) p.atkUpT--;
        p.atkUp = p.atkUpT > 0 ? 0.15 : 0;
        if (p.reflectT > 0) p.reflectT--;
        if (p.giapT > 0) p.giapT--;
        if (swordBoostT > 0) swordBoostT--;
        if (p.talisCd > 0) p.talisCd--;
        // Phù Lục Sư: cứ 3 lượt vẽ lại 1 lá phù đã dùng
        if (p.cls === "phu_luc" && pt % 4 === 0) {
          for (const k of ["loi", "kim", "cam"])
            if (!p.talis[k]) {
              p.talis[k] = 1;
              break;
            }
        }
        for (const k of ["w", "o", "c"]) p.cd[k] = Math.max(0, p.cd[k] - 1);
        p.guard = false;
        p.stackAtk =
          p.cls === "vo_phu" ? p.stacks * 0.03 : p.cls === "binh_gia" ? p.stacks * 0.03 : 0;
        if (p.cls === "vo_phu" && p.cur < p.hp * 0.3) p.defMul = 1.3;
        else p.defMul = 1;
        if (p.cls === "binh_gia" && p.giapT > 0) p.defMul = 1.2;
        const nextHeavy = (b.acts + 1) % 4 === 0;
        let dmg = 0,
          acted = false;
        const off = p.off;
        // 1) uống đan
        if (p.cur < p.hp * 0.35 && p.pots > 0) {
          p.cur = Math.min(p.hp, p.cur + p.hp * 0.3);
          p.pots--;
          acted = true;
        }
        // 2) phòng thủ trước Tụ Lực
        if (!acted && nextHeavy) {
          if (off && p.cd.o === 0 && ["shield", "heal", "reflect"].includes(off.type)) {
            if (off.type === "shield") p.shield = Math.max(p.shield, p.hp * off.val);
            if (off.type === "heal") {
              p.cur = Math.min(p.hp, p.cur + p.hp * off.val);
              p.atkUpT = 2;
            }
            if (off.type === "reflect") p.reflectT = 2;
            p.cd.o = off.cd;
            acted = true;
          } else if (p.cls === "phu_luc" && p.talis.kim && p.talisCd === 0) {
            p.shield = Math.max(p.shield, p.hp * 0.25);
            p.drT = 3;
            p.drVal = 0.2;
            p.talis.kim = 0;
            p.talisCd = 2;
            acted = true;
          } else if (p.cls === "binh_gia" && p.cd.c === 0) {
            p.shield = Math.max(p.shield, p.hp * 0.3);
            p.giapT = 3;
            p.cd.c = 6;
            acted = true;
          } else if (p.cls === "mac_gia" && p.cd.c === 0 && pup) {
            pup.fortT = 2;
            if (pup.cur <= 0) pup.cur = pup.hp * 0.5;
            p.cd.c = 5;
            acted = true;
          } else if (p.shield <= 0) {
            p.guard = true;
            p.cur = Math.min(p.hp, p.cur + p.hp * 0.05);
            acted = true;
          }
        }
        // 3) Bản Mệnh Thần Thông tấn công
        if (!acted && p.cls === "kiem_tu" && p.cd.c === 0) {
          dmg = doHits([2.2], { pen: 0.3, forceCrit: p.first });
          swordBoostT = 2;
          p.cd.c = 5;
          acted = true;
        }
        if (!acted && p.cls === "vo_phu" && p.cd.c === 0) {
          const h = [0.7, 0.9, 1.1];
          if (p.stacks >= 4) h.push(1.3);
          dmg = doHits(h);
          p.cd.c = 5;
          acted = true;
        }
        if (!acted && p.cls === "phu_luc" && p.talisCd === 0 && (p.talis.cam || p.talis.loi)) {
          if (p.talis.cam && b.spdDownT === 0) {
            b.spdDownT = 3;
            b.noHealT = 3;
            dmg = doHits([1.0]);
            p.talis.cam = 0;
          } else if (p.talis.loi) {
            dmg = doHits([2.4], { pen: 0.25 });
            p.talis.loi = 0;
          } else {
            dmg = doHits([1.0]);
            p.talis.cam = 0;
          }
          p.talisCd = 2;
          acted = true;
        }
        if (!acted && p.cls === "nho_gia" && p.cd.c === 0) {
          dmg = doHits([2.0]);
          b.defDownT = 3;
          b.defDownVal = 0.25;
          p.cd.c = 5;
          acted = true;
        }
        // 4) Binh Khí Kỹ
        if (!acted && p.cd.w === 0) {
          const s = p.w.skill;
          dmg = doHits(s.hits, { pen: s.pen || 0, forceCrit: p.first && p.cls === "kiem_tu" });
          if (s.heal) p.cur = Math.min(p.hp, p.cur + dmg * s.heal);
          if (s.healPct) p.cur = Math.min(p.hp, p.cur + p.hp * s.healPct);
          if (s.atkDown) {
            b.atkDownT = 2 + (p.cls === "nho_gia" ? 1 : 0);
            b.atkDownVal = s.atkDown;
          }
          if (s.spdDown) b.spdDownT = 2;
          if (s.stun) tryStun(s.stun);
          if (s.gaugePull) b.gauge = Math.max(0, b.gauge - s.gaugePull);
          p.cd.w = s.cd - (p.w.two ? 1 : 0);
          acted = true;
        }
        // 5) Phụ Khí tấn công / khống chế
        if (
          !acted &&
          off &&
          p.cd.o === 0 &&
          ["dmg", "stun", "debuff", "puppet"].includes(off.type)
        ) {
          if (off.type === "dmg") {
            dmg = doHits(off.hits);
            b.dots.push({ v: p.atk * off.burn, t: 2 });
          }
          if (off.type === "stun") {
            dmg = doHits(off.hits);
            tryStun(off.stun);
          }
          if (off.type === "debuff") {
            dmg = doHits(off.hits);
            b.atkDownT = 2 + (p.cls === "nho_gia" ? 1 : 0);
            b.atkDownVal = off.atkDown;
            b.spdDownT = 2;
          }
          if (off.type === "puppet") {
            if (!pup || pup.cur <= 0)
              pup = { hp: p.hp * 0.25, cur: p.hp * 0.25, atkF: 0.6, share: 0.2, fortT: 0, temp: 3 };
            else pup.atkF += 0.15;
          }
          p.cd.o = off.cd;
          acted = true;
        }
        // 6) đánh thường
        if (!acted) {
          const r = hit(p, b, 1, { forceCrit: p.first && p.cls === "kiem_tu" });
          dmg = r.dmg;
          if (r.crit) onCrit();
          if (p.w.doubleBasic) {
            const r2 = hit(p, b, 0.15);
            dmg += r2.dmg;
          }
          if (p.cls === "vo_phu") p.stacks = Math.min(5, p.stacks + 1);
        }
        p.first = false;
        applyDmgToBoss(dmg);
        // phi kiếm ôn dưỡng
        if (p.cls === "kiem_tu") {
          const r = hit(p, b, swordBoostT > 0 ? 0.3 : 0.12);
          applyDmgToBoss(r.dmg);
        }
        // khôi lỗi hành động
        if (pup && pup.cur > 0) {
          const r = hit({ ...p, atk: p.atk * pup.atkF, pen: p.pen }, b, 1);
          applyDmgToBoss(r.dmg);
          if (pup.temp && --pup.temp <= 0) pup.cur = 0;
          if (pup.fortT > 0) pup.fortT--;
        }
        // Thụ Yêu kiểu hồi máu (chung): boss hồi nếu có cờ regen
        if (b.cur <= 0) return { win: true, t: pt };
      } else {
        b.gauge -= 1000;
        b.acts++;
        if (b.stunImm > 0) b.stunImm--;
        if (b.stunned) {
          b.stunned = false;
          continue;
        }
        const enr = pt >= 20 ? 1.5 : 1;
        const mult = (b.acts % 4 === 0 ? 2.0 : 1.0) * enr;
        const r = hit({ ...b }, { ...p, def: p.def * (p.defMul || 1) }, mult);
        let dmg = r.dmg;
        if (p.guard) dmg *= 0.5;
        if (pup && pup.cur > 0) {
          const sh = dmg * (pup.fortT > 0 ? 0.6 : pup.share);
          pup.cur -= sh;
          dmg -= sh;
        }
        const s = Math.min(p.shield, dmg);
        p.shield -= s;
        dmg -= s;
        if (p.reflectT > 0) b.cur -= r.dmg * 0.5;
        if (p.cls === "binh_gia") {
          p.stacks = Math.min(5, p.stacks + 1);
          if (p.giapT > 0 && p.shield > 0) b.cur -= r.dmg * 0.2;
        }
        p.cur -= dmg;
        if (p.cur <= 0) return { win: false, t: pt };
        if (b.cur <= 0) return { win: true, t: pt };
      }
    }
  }
}
function sim(p, b, n = 2500) {
  let w = 0,
    t = 0;
  for (let i = 0; i < n; i++) {
    const r = fight(p, b);
    if (r.win) {
      w++;
      t += r.t;
    }
  }
  return { wr: w / n, t: w ? t / w : 0 };
}

// Boss v1 (giữ nguyên)
const BOSSES = [
  ["Phong Lang", 5, 420, 41, 15, 105],
  ["Thụ Yêu", 10, 800, 87, 33, 80],
  ["Địa Tinh", 15, 1020, 124, 47, 100],
  ["Thạch Khôi", 20, 1470, 214, 138, 70],
  ["Chu Hậu", 25, 2410, 239, 96, 110],
  ["Độc Giao", 30, 3640, 320, 115, 90],
  ["Dung Nham", 35, 3880, 414, 146, 105],
  ["Viêm Ma", 40, 5600, 436, 167, 100],
  ["Băng Hồn", 45, 5340, 671, 274, 95],
  ["Long Vương", 50, 11250, 685, 280, 100],
];
const BUILDS = [
  ["kiem_tu", "truong_kiem", "ho_lo"],
  ["kiem_tu", "trong_kiem", null],
  ["vo_phu", "quyen_sao", "ho_lo"],
  ["vo_phu", "song_chuy", null],
  ["phu_luc", "phu_but", "phap_an"],
  ["phu_luc", "phat_tran", "ho_thuan"],
  ["nho_gia", "gioi_xich", "linh_dang"],
  ["nho_gia", "co_cam", null],
  ["binh_gia", "truong_thuong", null],
  ["binh_gia", "dai_dao", "ho_thuan"],
  ["mac_gia", "co_quan_no", "khoi_loi_ti"],
  ["mac_gia", "phi_trao", "bat_quai"],
];
const hpScale = Number(process.argv[2] || 1),
  atkScale = Number(process.argv[3] || 1);
const MODE = process.argv[4] || "table";
if (MODE === "tune") {
  // Dò hệ số Công của từng boss để winrate trung bình 12 build đạt mục tiêu
  const lines = [];
  BOSSES.forEach(([name, L, hp, atk, def, spd], i) => {
    const target = i % 2 === 0 ? 0.9 : 0.75;
    let lo = 0.4,
      hi = 2.0;
    for (let it = 0; it < 9; it++) {
      const k = (lo + hi) / 2;
      let s = 0;
      for (const [c, w, o] of BUILDS)
        s += sim(
          player(L, c, w, o),
          { lv: L, hp, atk: atk * k, def, spd, crit: 5, cdmg: 150 },
          300
        ).wr;
      if (s / BUILDS.length > target) lo = k;
      else hi = k;
    }
    const k = (lo + hi) / 2;
    const wrs = BUILDS.map(
      ([c, w, o]) =>
        sim(player(L, c, w, o), { lv: L, hp, atk: atk * k, def, spd, crit: 5, cdmg: 150 }, 800).wr
    );
    lines.push(
      `${name} L${L}: atk x${k.toFixed(2)} => ATK ${round(atk * k)} | min ${(Math.min(...wrs) * 100).toFixed(0)}% max ${(Math.max(...wrs) * 100).toFixed(0)}% avg ${((wrs.reduce((a, b) => a + b) / wrs.length) * 100).toFixed(0)}% | ${wrs.map((x) => (x * 100).toFixed(0)).join(" ")}`
    );
  });
  console.log(lines.join("\n"));
  process.exit(0);
}
const out = [];
out.push("build".padEnd(28) + BOSSES.map((b) => b[0].slice(0, 9).padStart(10)).join(""));
const avgByBoss = BOSSES.map(() => 0);
for (const [c, w, o] of BUILDS) {
  const cells = BOSSES.map(([, L, hp, atk, def, spd], i) => {
    const p = player(L, c, w, o);
    const s = sim(
      p,
      { lv: L, hp: hp * hpScale, atk: atk * atkScale, def, spd, crit: 5, cdmg: 150 },
      1500
    );
    avgByBoss[i] += s.wr / BUILDS.length;
    return `${(s.wr * 100).toFixed(0)}%/${s.t.toFixed(0)}`.padStart(10);
  });
  out.push(`${c}+${w}${o ? "+" + o : ""}`.padEnd(28) + cells.join(""));
}
out.push("AVG".padEnd(28) + avgByBoss.map((v) => `${(v * 100).toFixed(0)}%`.padStart(10)).join(""));
// gear kém 1 bậc (khu 3+)
const under = BOSSES.slice(3).map(([, L, hp, atk, def, spd]) => {
  let s = 0;
  for (const [c, w, o] of BUILDS)
    s += sim(
      player(L, c, w, o, gearProfile(Math.max(1, L - 10))),
      { lv: L, hp: hp * hpScale, atk: atk * atkScale, def, spd, crit: 5, cdmg: 150 },
      400
    ).wr;
  return `${((s / BUILDS.length) * 100).toFixed(0)}%`;
});
out.push("under-geared (Z2-boss..Z5): " + under.join(" "));
console.log(out.join("\n"));
