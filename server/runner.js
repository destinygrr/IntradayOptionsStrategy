// server/runner.js
// Ravikiran BOT — Main Entry Point
// Single job — loops every 60s — sends max 4 alerts per trade
//
// ALIGNED WITH PYTHON PAPER ENGINE (rules):
//   Trade 1: ₹1,100 MTM → EXIT + stop day | 20% target → EXIT + stop day
//            SL 15% → exit, allow Trade 2
//   Trade 2: ₹1,100 MTM → move SL to Stage 1 (₹1,100 + slippage buffer)
//            Full recovery → move SL to Stage 2 (recovery + slippage buffer)
//            Target 20% (recovery <= 20% profit) or extended target 25/30/35/40%
//            Exit at target, moved SL, or 02:45 PM IST forced exit → stop day
//   MAX 2 trades per day (fixed)
'use strict';

const upstoxService                 = require('./upstoxService');
const signalEngine                  = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                         = require('https');
const fs                            = require('fs');
const path                          = require('path');

// ─── Constants ────────────────────────────────────────────────────────────────
// Aligned with python/config.py and python/risk.py
const LOT_SIZE         = 65;
const TRAIL_MTM        = 1100;             // ₹1,100 gross MTM
const TARGET_PCT       = 0.20;             // Trade 1 target / Trade 2 Case A
const SL_PCT           = 0.15;             // initial SL 15%
const MAX_TRADES_DAY   = 2;                // FIXED: only Trade 1 + Trade 2
const TRADE2_EXIT_HHMM = 1445;             // 02:45 PM IST forced exit for Trade 2
const TRADE2_TARGET_CHOICES = [0.25, 0.30, 0.35, 0.40];
const SIGNAL_ONLY_MODE = (process.env.SIGNAL_ONLY_MODE || '').toLowerCase() === 'true';
const EXPIRY_DAY_ENTRY_HHMM = 930;          // expiry day: no entries before 09:30 AM
const ENTRY_START_HHMM      = 930;          // every day: no entries before 09:30 AM
const UPSTOX_CONTRACT_URL = 'https://api.upstox.com/v2/option/contract';

// Trade 2 extended target from workflow dropdown (default 0.40)
const TRADE2_TARGET_PCT = (() => {
  const raw = parseFloat(process.env.TRADE2_EXTENDED_TARGET);
  if (Number.isNaN(raw)) return 0.40;
  const val = raw > 1 ? raw / 100 : raw;
  const rounded = Math.round(val * 100) / 100;
  return TRADE2_TARGET_CHOICES.includes(rounded) ? rounded : 0.40;
})();

// ─── Expiry calendar (cached per IST day) ────────────────────────────────────
let expiryCache = { date: null, info: null, failedAt: 0 };

function getISTDateStr() {
  const d = getISTDate();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function fetchUpstoxJson(urlStr, token) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const req = https.request({
      hostname: u.hostname,
      path: u.pathname + u.search,
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${token}`,
        'Accept': 'application/json',
      },
    }, (res) => {
      let data = '';
      res.on('data', c => data += c);
      res.on('end', () => {
        try {
          const parsed = JSON.parse(data);
          if (res.statusCode >= 200 && res.statusCode < 300 && parsed.status === 'success') {
            resolve(parsed);
          } else {
            reject(new Error(parsed?.errors?.[0]?.message || `HTTP ${res.statusCode}`));
          }
        } catch (e) {
          reject(e);
        }
      });
    });
    req.on('error', reject);
    req.end();
  });
}

async function getExpiryInfo() {
  const today = getISTDateStr();
  if (expiryCache.date === today && expiryCache.info) return expiryCache.info;
  if (expiryCache.date === today && Date.now() - expiryCache.failedAt < 60000) return null;
  const token = process.env.UPSTOX_ACCESS_TOKEN || process.env.UPSTOX_ANALYTICS_TOKEN;
  if (!token) return null;
  try {
    const url = `${UPSTOX_CONTRACT_URL}?instrument_key=${encodeURIComponent('NSE_INDEX|Nifty 50')}`;
    const res = await fetchUpstoxJson(url, token);
    const expiries = [...new Set((res.data || []).map(c => c.expiry).filter(Boolean))].sort();
    const future = expiries.filter(e => e >= today);
    const after  = expiries.filter(e => e > today);
    const info = {
      today,
      isExpiryDay: future.length > 0 && future[0] === today,
      nearestExpiry: future[0] || null,
      nextExpiry: after[0] || null,
    };
    expiryCache = { date: today, info, failedAt: 0 };
    console.log(
      `📅 Expiry calendar: today=${today} | nearest=${info.nearestExpiry} | ` +
      `next=${info.nextExpiry} | expiryDay=${info.isExpiryDay}`
    );
    return info;
  } catch (e) {
    expiryCache = { date: today, info: null, failedAt: Date.now() };
    console.error('⚠️  Expiry calendar fetch failed:', e.message);
    return null;
  }
}

// ─── Active trade state (in-memory) ──────────────────────────────────────────
let activeSignal = null;
let tradesToday  = 0;                  // entries taken today (max 2)
let dayStopped   = false;              // true = no more entries today
let trade1GrossLoss = 0;               // positive ₹ magnitude of Trade 1 loss
let trade1Charges   = 0;               // Trade 1 round-trip charges ₹
let trade1Slippage  = 0;               // Trade 1 entry slippage ₹

// ─── Sleep ────────────────────────────────────────────────────────────────────
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

// ─── IST helpers ─────────────────────────────────────────────────────────────
function getISTDate() {
  return new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
}
function getISTTimeStr() {
  return getISTDate().toLocaleTimeString('en-IN', {
    hour: '2-digit', minute: '2-digit', hour12: true,
  });
}
function getISTTimeNum() {
  const ist = getISTDate();
  return ist.getHours() * 100 + ist.getMinutes();
}
function isTrade2ExitTime() {
  return getISTTimeNum() >= TRADE2_EXIT_HHMM;
}

// ─── Approx round-trip charges (same rates as python/cost_model.py) ──────────
function estimateCharges(qty, buyPrice, sellPrice) {
  const buyValue  = qty * buyPrice;
  const sellValue = qty * sellPrice;
  const turnover  = buyValue + sellValue;
  const brokerage = 10 * 2;                 // ₹10 per order
  const stt       = sellValue * 0.0015;     // 0.15% sell premium
  const txn       = turnover  * 0.0003553;
  const stamp     = buyValue  * 0.00003;
  const sebi      = turnover  * 0.000001;
  const ipft      = turnover  * 0.000001;
  const gst       = (brokerage + txn + sebi + ipft) * 0.18;
  const total     = brokerage + stt + txn + stamp + sebi + ipft + gst;
  return Math.round(total * 100) / 100;
}

// ─── ATM strike ──────────────────────────────────────────────────────────────
function getATMStrike(spot) {
  return Math.round(spot / 50) * 50;
}

// ─── Market hours ─────────────────────────────────────────────────────────────
function isMarketOpen() {
  const ist  = getISTDate();
  const day  = ist.getDay();
  const time = ist.getHours() * 100 + ist.getMinutes();
  console.log(`🕐 IST check: day=${day} time=${time}`);
  if (day === 0 || day === 6) return false;
  if (time < 915)             return false;
  if (time >= 1515)           return false;
  return true;
}

// ─── Get live premium for a specific strike+type from option chain ─────────────
function getLivePremium(optionChain, strike, type) {
  const rows = optionChain?.filtered?.data || [];
  const row  = rows.find(r => r.strikePrice === strike);
  if (!row) return null;
  return row[type]?.lastPrice ?? null;
}

// ─── Get live delta for a specific strike+type from option chain ───────────────
function getLiveDelta(optionChain, strike, type) {
  const rows = optionChain?.filtered?.data || [];
  const row  = rows.find(r => r.strikePrice === strike);
  if (!row) return null;
  const raw = row[type]?.delta ?? null;
  if (raw === null || raw === 0) return null;
  return Math.abs(raw);
}

// ─── Get Support/Resistance from HIGHEST CHANGE IN OI ────────────────────────
function getSupportResistance(optionChain) {
  const rows = optionChain?.filtered?.data || [];
  let maxCEChg = -Infinity, resistanceStrike = null;
  let maxPEChg = -Infinity, supportStrike    = null;
  for (const row of rows) {
    const ceChg = row.CE?.changeinOpenInterest ?? 0;
    const peChg = row.PE?.changeinOpenInterest ?? 0;
    if (ceChg > maxCEChg) { maxCEChg = ceChg; resistanceStrike = row.strikePrice; }
    if (peChg > maxPEChg) { maxPEChg = peChg; supportStrike    = row.strikePrice; }
  }
  return { supportStrike, resistanceStrike };
}

// ─── Write signal JSON for Python paper engine ────────────────────────────────
// Called ONCE when a new entry signal fires.
// Python engine.py reads this file on every loop tick.
function writeSignalJSON(signal, active, optionChain) {
  try {
    const dataDir = path.join(__dirname, '..', 'python', 'data');
    if (!fs.existsSync(dataDir)) {
      fs.mkdirSync(dataDir, { recursive: true });
    }
    const { supportStrike, resistanceStrike } = getSupportResistance(optionChain);
    const payload = {
      signal_id        : `${active.atmStrike}_${active.direction}_${Date.now()}`,
      written_at       : new Date().toISOString(),
      direction        : active.direction,
      atm_strike       : active.atmStrike,
      entry_premium    : active.entryPremium,
      entry_spot       : active.entrySpot,
      entry_delta      : active.entryDelta,
      sl_price         : active.slPrice,
      trail_price      : active.trailPrice,
      target_price     : active.targetPrice,
      signal_name      : signal.signal,
      confidence       : signal.confidence,
      total_score      : signal.totalScore,
      rule_results     : signal.ruleResults || [],
      expiry           : active.expiry || signal.marketSnapshot?.expiry || null,
      vix              : signal.marketSnapshot?.vix?.value || null,
      support_strike   : supportStrike,
      resistance_strike: resistanceStrike,
    };
    fs.writeFileSync(
      path.join(dataDir, 'latest_signal.json'),
      JSON.stringify(payload, null, 2)
    );
    console.log('📝 Signal written to python/data/latest_signal.json');
  } catch (e) {
    console.error('⚠️  Could not write signal JSON:', e.message);
  }
}

// ─── Clear signal JSON when trade closes ──────────────────────────────────────
// Python engine stops tracking position when file is removed.
function clearSignalJSON() {
  try {
    const filePath = path.join(
      __dirname, '..', 'python', 'data', 'latest_signal.json'
    );
    if (fs.existsSync(filePath)) {
      fs.unlinkSync(filePath);
      console.log('🗑️  Signal JSON cleared (trade closed).');
    }
  } catch (e) {
    console.error('⚠️  Could not clear signal JSON:', e.message);
  }
}

// ─── Telegram sender ──────────────────────────────────────────────────────────
function sendTelegram(message) {
  return new Promise((resolve, reject) => {
    if (SIGNAL_ONLY_MODE) {
      console.log('🔇 SIGNAL_ONLY_MODE — Telegram alert skipped');
      return resolve();
    }
    const token   = process.env.TELEGRAM_BOT_TOKEN;
    const chat_id = process.env.TELEGRAM_CHAT_ID;
    if (!token || !chat_id) {
      console.warn('⚠️  Telegram credentials missing.');
      return resolve();
    }
    const body = JSON.stringify({ chat_id, text: message, parse_mode: 'HTML' });
    const req  = https.request({
      hostname : 'api.telegram.org',
      path     : `/bot${token}/sendMessage`,
      method   : 'POST',
      headers  : {
        'Content-Type'   : 'application/json',
        'Content-Length' : Buffer.byteLength(body),
      },
    }, (res) => {
      let data = '';
      res.on('data', c => data += c);
      res.on('end',  () => resolve(data));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

// ─── Build ENTRY alert ────────────────────────────────────────────────────────
function buildEntryMessage(signal, active, optionChain) {
  const {
    atmStrike,
    direction    : optType,
    entryPremium : premium,
    entrySpot    : spot,
    entryDelta   : delta,
  } = active;
  const score     = signal.totalScore;
  const scoreSign = score > 0 ? `+${score}` : `${score}`;
  const stars     = signal.confidence === 'HIGH' ? '⭐⭐' : '⭐';
  const lotCost   = Math.round(premium * LOT_SIZE).toLocaleString('en-IN');
  const dir       = optType === 'CE' ? 1 : -1;
  const isTrade2  = active.tradeNo === 2;
  const tradeLabel = isTrade2 ? ' — TRADE 2 (RECOVERY)' : ' — TRADE 1';
  const slPrice   = parseFloat((premium * (1 - SL_PCT)).toFixed(2));
  const slDrop    = parseFloat((premium * SL_PCT).toFixed(2));
  const slPts     = delta > 0 ? Math.round(slDrop / delta) : 0;
  const slSpot    = Math.round(spot - dir * slPts);
  const targetPct = active.targetPct ?? TARGET_PCT;
  const targetPctTxt = `${Math.round(targetPct * 100)}%`;
  const targetPrice = parseFloat((premium * (1 + targetPct)).toFixed(2));
  const tgtGain     = parseFloat((premium * targetPct).toFixed(2));
  const tgtPts      = delta > 0 ? Math.round(tgtGain / delta) : 0;
  const tgtSpot     = Math.round(spot + dir * tgtPts);
  const trailPrice  = active.trailPrice;
  const trailGain   = parseFloat((trailPrice - premium).toFixed(2));
  const trailPts    = delta > 0 ? Math.round(trailGain / delta) : 0;
  const trailSpot   = Math.round(spot + dir * trailPts);
  const { supportStrike, resistanceStrike } = getSupportResistance(optionChain);
  const r   = signal.ruleResults || [];
  const fmt = v => v == null ? 'N/A' : (v > 0 ? `+${v}` : `${v}`);
  const vix = signal.marketSnapshot?.vix?.value ?? 'N/A';
  return `🎯 <b>Ravikiran BOT — ENTRY SIGNAL${tradeLabel}</b>
━━━━━━━━━━━━━━━━━━━━━━━
Signal     : <b>${signal.signal}</b>
Confidence : ${signal.confidence} ${stars}
Score      : ${scoreSign} / 10
━━━━━━━━━━━━━━━━━━━━━━━
Spot Price : ₹${Number(spot).toLocaleString('en-IN')}
Strike     : ${atmStrike} ${optType} (ATM)
Expiry     : ${active.expiry || 'N/A'}
Premium    : ₹${premium}  │  1 Lot Cost: ₹${lotCost}
Delta      : ${delta.toFixed(3)} (live from Upstox)
━━━━━━━━━━━━━━━━━━━━━━━
Stop Loss  : ₹${slPrice} (15% loss on ₹${premium})
            📍 ≈ Approx Spot SL    : ${slSpot.toLocaleString('en-IN')} (${slPts} pts)
            Exit if premium ₹${slPrice} OR spot ≈ ${slSpot.toLocaleString('en-IN')}
━━━━━━━━━━━━━━━━━━━━━━━
Target     : ₹${targetPrice} (${targetPctTxt} profit on ₹${premium})
            📍 ≈ Approx Spot Target : ${tgtSpot.toLocaleString('en-IN')} (${tgtPts} pts)
─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─
${isTrade2 ? `Recovery   : ₹${Math.round(active.recoveryAmount).toLocaleString('en-IN')} (Trade 1 loss + charges + slippage)
Stage 1 SL : ₹${active.stage1Lock} at ₹${TRAIL_MTM} MTM (locks ₹${TRAIL_MTM} + slippage)
            📍 ≈ Approx Spot Trail  : ${trailSpot.toLocaleString('en-IN')} (${trailPts} pts)
Stage 2 SL : ₹${active.stage2Lock} at full recovery (locks recovery + slippage)
⏰ Exit    : ${targetPctTxt} target OR 02:45 PM IST forced exit
            → NO exit at ₹${TRAIL_MTM} MTM — SL moves instead` : `MTM Exit   : When premium hits ₹${trailPrice} (₹${TRAIL_MTM} MTM / ${LOT_SIZE} lot)
            📍 ≈ Approx Spot Trail  : ${trailSpot.toLocaleString('en-IN')} (${trailPts} pts)
            → EXIT FULLY + STOP DAY at ₹${TRAIL_MTM} MTM
            → 20% target also = EXIT + STOP DAY`}
━━━━━━━━━━━━━━━━━━━━━━━
📊 Rule Breakdown:
PCR        : ${fmt(r[0]?.score)}  (${r[0]?.value ?? ''})
Max Pain   : ${fmt(r[1]?.score)}  (${r[1]?.value ?? ''})
OI S/R     : ${fmt(r[2]?.score)}  (Support: ${supportStrike ?? 'N/A'} | Resistance: ${resistanceStrike ?? 'N/A'}) [Change OI]
Change OI  : ${fmt(r[3]?.score)}  (${r[3]?.value ?? ''})
IV Skew    : ${fmt(r[4]?.score)}  (ATM IV: ${r[4]?.value ?? ''}%)
VIX        : ${fmt(r[5]?.score)}  (VIX: ${vix})
Vol-OI     : ${fmt(r[6]?.score)}  (${r[6]?.value ?? ''})
━━━━━━━━━━━━━━━━━━━━━━━
⏰ Entry    : ${getISTTimeStr()} IST
⚠️ Exit by 3:15 PM IST
📌 Manual Execution Only`;
}

// ─── Build TRADE 2 STAGE SL alert ─────────────────────────────────────────────
function buildStageMessage(active, stage, currentPremium) {
  const lock  = stage === 2 ? active.stage2Lock : active.stage1Lock;
  const title = stage === 2
    ? '🔒 <b>Ravikiran BOT — TRADE 2 STAGE 2: FULL RECOVERY LOCKED</b>'
    : '🔒 <b>Ravikiran BOT — TRADE 2 STAGE 1: SL MOVED</b>';
  const note  = stage === 2
    ? `✅ Recovery covered — SL locks full recovery ₹${Math.round(active.recoveryAmount).toLocaleString('en-IN')} + slippage.`
    : `✅ ₹${TRAIL_MTM} MTM hit — SL locks ₹${TRAIL_MTM} + slippage.`;
  return `${title}
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Current Premium: ₹${currentPremium}
MTM Profit     : ₹${((currentPremium - active.entryPremium) * LOT_SIZE).toFixed(0)} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
${note}
🔴 NEW SL  : ₹${lock}
🟢 Target  : ₹${active.targetPrice} (${Math.round(active.targetPct * 100)}%)
━━━━━━━━━━━━━━━━━━━━━━━
📌 HOLD — Trade 2 continues (no exit at ₹${TRAIL_MTM} MTM)
⏰ Exit at target OR 02:45 PM IST
⏰ Time    : ${getISTTimeStr()} IST
📌 Manual Execution Only`;
}

// ─── Build TARGET / MTM EXIT alert ────────────────────────────────────────────
function buildTargetMessage(active, currentPremium, isMtmExit = false) {
  const profit = ((currentPremium - active.entryPremium) * LOT_SIZE).toFixed(0);
  const head = isMtmExit
    ? `✅ ₹${TRAIL_MTM} MTM PROFIT — EXIT FULLY + STOP DAY`
    : `✅ ${Math.round(active.targetPct * 100)}% TARGET HIT!`;
  const tail = active.tradeNo === 2
    ? '🛑 TRADE 2 CLOSED — NO MORE TRADES TODAY'
    : '🛑 STOP DAY — NO MORE TRADES TODAY';
  return `🟢 <b>Ravikiran BOT — ${active.tradeNo === 2 ? 'TRADE 2' : 'TRADE 1'} EXIT NOW</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Exit Premium   : ₹${currentPremium}
━━━━━━━━━━━━━━━━━━━━━━━
${head}
MTM Profit     : ₹${profit} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
📌 EXIT TRADE NOW
${tail}
⏰ Time    : ${getISTTimeStr()} IST`;
}

// ─── Build SL alert ───────────────────────────────────────────────────────────
function buildSLMessage(active, currentPremium) {
  const loss   = ((active.entryPremium - currentPremium) * LOT_SIZE).toFixed(0);
  const slType = active.tradeNo === 2 && active.stage >= 1
    ? 'TRAIL SL (RECOVERY LOCKED)'
    : 'STOP LOSS';
  const hitLine = active.tradeNo === 2
    ? '🛑 TRADE 2 CLOSED — NO MORE TRADES TODAY'
    : '❌ STOP LOSS HIT! TRADE 2 ALLOWED IF SIGNAL FIRES';
  return `🔴 <b>Ravikiran BOT — ${slType} HIT! EXIT NOW</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Exit Premium   : ₹${currentPremium}
SL Level       : ₹${active.slPrice}
━━━━━━━━━━━━━━━━━━━━━━━
${hitLine}
MTM Loss       : ₹${loss} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
📌 EXIT TRADE NOW
⏰ Time    : ${getISTTimeStr()} IST`;
}

// ─── Build TRADE 2 02:45 PM FORCED EXIT alert ─────────────────────────────────
function buildTrade2TimeExitMessage(active, currentPremium) {
  const pnl = ((currentPremium - active.entryPremium) * LOT_SIZE).toFixed(0);
  return `⏰ <b>Ravikiran BOT — TRADE 2 02:45 PM FORCED EXIT</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Exit Premium   : ₹${currentPremium}
MTM P&L        : ₹${pnl} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
⏰ 02:45 PM IST — TRADE 2 FORCED EXIT
🛑 NO MORE TRADES TODAY
━━━━━━━━━━━━━━━━━━━━━━━
📌 EXIT TRADE NOW
⏰ Time    : ${getISTTimeStr()} IST`;
}

// ─── Build MARKET CLOSE EXIT alert ───────────────────────────────────────────
function buildMarketCloseMessage(active) {
  return `🔔 <b>Ravikiran BOT — MARKET CLOSING EXIT</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
Entry      : ₹${active.entryPremium}
Entry Time : ${active.entryTime} IST
━━━━━━━━━━━━━━━━━━━━━━━
⏰ 3:15 PM IST — EXIT TRADE NOW!
━━━━━━━━━━━━━━━━━━━━━━━
📌 Rule: Never carry intraday options overnight
📌 Manual Execution Only`;
}

// ─── Save to journal ──────────────────────────────────────────────────────────
function saveToJournal(data) {
  try {
    const entries = readJournal();
    entries.push({ ...data, timestamp: getISTDate().toISOString() });
    writeJournal(entries);
  } catch (e) {
    console.error('Journal save failed:', e.message);
  }
}

// ─── MAIN LOOP ────────────────────────────────────────────────────────────────
async function main() {
  console.log('🤖 Ravikiran BOT — loop started');

  while (!isMarketOpen()) {
    const ist  = getISTDate();
    if (ist.getDay() === 0 || ist.getDay() === 6) {
      console.log('🕐 Weekend — exiting.'); process.exit(0);
    }
    const time = ist.getHours() * 100 + ist.getMinutes();
    if (time >= 1515) {
      console.log('🕐 Market already closed — exiting.'); process.exit(0);
    }
    console.log('⏳ Waiting for market to open...');
    await sleep(30000);
  }

  while (true) {
    // ── CHECK 1: Market close at TOP of loop ──
    if (!isMarketOpen()) {
      console.log('🏁 Market closed — breaking loop (top check).');
      break;
    }

    console.log('\n─────────────────────────────────');
    try {
      const [spotPrice, optionChain, vixRaw] = await Promise.all([
        upstoxService.getSpotPrice(),
        upstoxService.getOptionChain('NSE_INDEX|Nifty 50'),
        upstoxService.getVIX(),
      ]);

      const vixData = typeof vixRaw === 'number'
        ? { last: vixRaw, percentChange: 0 }
        : (vixRaw || null);

      const atmStrike = getATMStrike(spotPrice);
      console.log(`📈 Spot: ₹${spotPrice} | ATM: ${atmStrike} | VIX: ${vixData?.last ?? 'N/A'}`);

      // ── CASE 1: Active trade exists → monitor it ──
      if (activeSignal) {
        const livePremium = getLivePremium(
          optionChain, activeSignal.atmStrike, activeSignal.direction
        );
        const isTrade2 = activeSignal.tradeNo === 2;
        console.log(
          `👁️  Monitoring: T${activeSignal.tradeNo} ${activeSignal.atmStrike} ${activeSignal.direction}` +
          ` | Live: ₹${livePremium} | SL: ₹${activeSignal.slPrice}` +
          ` | Target: ₹${activeSignal.targetPrice} | Stage: ${activeSignal.stage}`
        );

        if (isTrade2 && isTrade2ExitTime()) {
          // 02:45 PM IST — Trade 2 forced exit
          console.log('⏰ 2:45 PM IST — Trade 2 forced exit.');
          await sendTelegram(buildTrade2TimeExitMessage(activeSignal, livePremium ?? activeSignal.entryPremium));
          saveToJournal({
            event: 'TRADE2_TIME_EXIT', ...activeSignal,
            exitPremium: livePremium, spotPrice,
          });
          clearSignalJSON();
          activeSignal = null;
          dayStopped = true;

        } else if (livePremium === null) {
          console.log('⚠️  Could not fetch live premium — skipping this tick.');
        } else if (isTrade2) {
          const mtm = (livePremium - activeSignal.entryPremium) * LOT_SIZE;

          if (livePremium >= activeSignal.targetPrice) {
            console.log(`🟢 TRADE 2 TARGET HIT! ₹${livePremium} ≥ ₹${activeSignal.targetPrice}`);
            await sendTelegram(buildTargetMessage(activeSignal, livePremium));
            saveToJournal({
              event: 'TARGET', ...activeSignal,
              exitPremium: livePremium, spotPrice,
            });
            clearSignalJSON();
            activeSignal = null;
            dayStopped = true;

          } else {
            // Stage 2 — full recovery covered (checked before Stage 1)
            if (
              activeSignal.stage < 2 &&
              activeSignal.recoveryAmount > 0 &&
              livePremium >= activeSignal.stage2Lock
            ) {
              activeSignal.stage = 2;
              if (activeSignal.stage2Lock > activeSignal.slPrice) {
                activeSignal.slPrice = activeSignal.stage2Lock;
              }
              console.log(`🔒 TRADE 2 STAGE 2 — recovery covered. SL → ₹${activeSignal.slPrice}`);
              await sendTelegram(buildStageMessage(activeSignal, 2, livePremium));
              saveToJournal({
                event: 'TRADE2_STAGE2', ...activeSignal,
                currentPremium: livePremium, spotPrice,
              });

            // Stage 1 — ₹1,100 MTM + slippage buffer covered — move SL, never exit
            } else if (activeSignal.stage < 1 && livePremium >= activeSignal.stage1Lock) {
              activeSignal.stage = 1;
              if (activeSignal.stage1Lock > activeSignal.slPrice) {
                activeSignal.slPrice = activeSignal.stage1Lock;
              }
              console.log(`🔒 TRADE 2 STAGE 1 — ₹${TRAIL_MTM} MTM. SL → ₹${activeSignal.slPrice}`);
              await sendTelegram(buildStageMessage(activeSignal, 1, livePremium));
              saveToJournal({
                event: 'TRADE2_STAGE1', ...activeSignal,
                currentPremium: livePremium, spotPrice,
              });
            }

            const slHit = activeSignal.stage >= 1
              ? livePremium < activeSignal.slPrice
              : livePremium <= activeSignal.slPrice;
            if (slHit) {
              // SL exit must never be below the set SL premium (paper rule).
              const exitPremium = livePremium < activeSignal.slPrice
                ? activeSignal.slPrice
                : livePremium;
              console.log(
                `🔴 TRADE 2 SL HIT! ₹${livePremium} ≤ ₹${activeSignal.slPrice}` +
                (exitPremium !== livePremium ? ` → exit at SL ₹${exitPremium}` : '')
              );
              await sendTelegram(buildSLMessage(activeSignal, exitPremium));
              saveToJournal({
                event: activeSignal.stage >= 1 ? 'TRAIL_SL_HIT' : 'SL_HIT', ...activeSignal,
                exitPremium, bookPremium: livePremium, spotPrice,
              });
              clearSignalJSON();
              activeSignal = null;
              dayStopped = true;
            } else {
              console.log(`📊 Trade 2 active — no trigger. Premium: ₹${livePremium} | MTM: ₹${mtm.toFixed(0)}`);
            }
          }

        } else {
          // ── TRADE 1: ₹1,100 MTM exit, 20% target exit, 15% SL allows Trade 2
          const mtm = (livePremium - activeSignal.entryPremium) * LOT_SIZE;

          if (mtm >= TRAIL_MTM) {
            console.log(`🟢 TRADE 1 MTM EXIT! ₹${livePremium} | MTM ₹${mtm.toFixed(0)}`);
            await sendTelegram(buildTargetMessage(activeSignal, livePremium, true));
            saveToJournal({
              event: 'MTM_PROFIT', ...activeSignal,
              exitPremium: livePremium, spotPrice,
            });
            clearSignalJSON();
            activeSignal = null;
            dayStopped = true;

          } else if (livePremium >= activeSignal.targetPrice) {
            console.log(`🟢 TRADE 1 TARGET HIT! ₹${livePremium} ≥ ₹${activeSignal.targetPrice}`);
            await sendTelegram(buildTargetMessage(activeSignal, livePremium));
            saveToJournal({
              event: 'TARGET', ...activeSignal,
              exitPremium: livePremium, spotPrice,
            });
            clearSignalJSON();
            activeSignal = null;
            dayStopped = true;

          } else if (livePremium <= activeSignal.slPrice) {
            // SL exit must never be below the set SL premium (paper rule).
            const exitPremium = livePremium < activeSignal.slPrice
              ? activeSignal.slPrice
              : livePremium;
            console.log(
              `🔴 TRADE 1 SL HIT! ₹${livePremium} ≤ ₹${activeSignal.slPrice}` +
              (exitPremium !== livePremium ? ` → exit at SL ₹${exitPremium}` : '')
            );
            await sendTelegram(buildSLMessage(activeSignal, exitPremium));
            saveToJournal({
              event: 'SL_HIT', ...activeSignal,
              exitPremium, bookPremium: livePremium, spotPrice,
            });
            clearSignalJSON();

            // Record Trade 1 loss for Trade 2 recovery amount
            trade1GrossLoss = Math.max(0, (activeSignal.entryPremium - exitPremium) * LOT_SIZE);
            trade1Charges   = estimateCharges(LOT_SIZE, activeSignal.entryPremium, exitPremium);
            trade1Slippage  = 0;
            activeSignal    = null;
            if (tradesToday >= MAX_TRADES_DAY) {
              dayStopped = true;
            } else {
              console.log(`🔄 Trade 2 allowed — recovery base ₹${(trade1GrossLoss + trade1Charges).toFixed(0)}`);
            }

          } else {
            console.log(`📊 Trade 1 active — no trigger. Premium: ₹${livePremium}`);
          }
        }

      // ── CASE 2: No active trade → look for new signal ──
      } else if (dayStopped || tradesToday >= MAX_TRADES_DAY) {
        console.log(`🛑 Day stopped — no new entry (trades today: ${tradesToday}). Exiting.`);
        clearSignalJSON();
        break;
      } else {
        // No entries before 09:30 AM (all days). Expiry day: buy next week expiry.
        const expiryInfo = await getExpiryInfo();
        const isExpiryDay = Boolean(expiryInfo && expiryInfo.isExpiryDay);
        if (getISTTimeNum() < ENTRY_START_HHMM) {
          console.log('⏳ Entries start at 09:30 AM. Watching...');
        } else if (isExpiryDay && !expiryInfo.nextExpiry) {
          console.log('⚠️  Expiry day — next-week expiry not found. Entry skipped.');
        } else {
        const signal   = signalEngine.generateSignal(optionChain, vixData, 'Nifty 50');
        const absScore = Math.abs(signal.totalScore);
        console.log(`🧠 Score: ${signal.totalScore} | Signal: ${signal.signal}`);

        if (absScore < 3) {
          console.log(`📭 Score ${signal.totalScore} below ±3 — watching...`);
        } else {
          const optType      = signal.totalScore > 0 ? 'CE' : 'PE';
          const entryPremium = getLivePremium(optionChain, atmStrike, optType)
                               ?? signal.strikeRecommendation?.intraday?.premium
                               ?? null;
          const rawDelta     = getLiveDelta(optionChain, atmStrike, optType);
          const entryDelta   = rawDelta ?? 0.5;
          console.log(
            `   Delta: ${entryDelta}${rawDelta ? ' (live)' : ' (fallback 0.5)'}`
          );

          if (!entryPremium) {
            console.log('⚠️  Could not get entry premium — skipping.');
          } else {
            const tradeNo     = tradesToday + 1;
            const slPrice     = parseFloat((entryPremium * (1 - SL_PCT)).toFixed(2));

            let recoveryAmount = 0;
            let targetPct      = TARGET_PCT;

            if (tradeNo === 2) {
              const t2EstCharges = estimateCharges(LOT_SIZE, entryPremium, entryPremium);
              recoveryAmount = trade1GrossLoss + trade1Charges + trade1Slippage + t2EstCharges;
              const profit20 = entryPremium * TARGET_PCT * LOT_SIZE;
              targetPct = recoveryAmount <= profit20 ? TARGET_PCT : TRADE2_TARGET_PCT;
            }

            const targetPrice = parseFloat((entryPremium * (1 + targetPct)).toFixed(2));
            const trailPrice  = parseFloat((entryPremium + TRAIL_MTM / LOT_SIZE).toFixed(2));
            const stage1Lock  = tradeNo === 2 ? trailPrice : null;
            const stage2Lock  = tradeNo === 2
              ? parseFloat((entryPremium + recoveryAmount / LOT_SIZE).toFixed(2))
              : null;

            activeSignal = {
              tradeNo,
              direction    : optType,
              atmStrike,
              expiry       : isExpiryDay
                ? expiryInfo.nextExpiry
                : (signal.marketSnapshot?.expiry || null),
              entryPremium,
              entrySpot    : spotPrice,
              entryDelta,
              slPrice,
              trailPrice,
              targetPrice,
              targetPct,
              recoveryAmount,
              stage        : 0,
              stage1Lock,
              stage2Lock,
              entryTime    : getISTTimeStr(),
            };
            tradesToday++;

            console.log(
              `📨 NEW SIGNAL (Trade ${tradeNo})! Entry: ₹${entryPremium} | Delta: ${entryDelta}` +
              ` | SL: ₹${slPrice} | Target: ₹${targetPrice} (${Math.round(targetPct * 100)}%)` +
              (tradeNo === 2
                ? ` | Recovery: ₹${recoveryAmount.toFixed(0)}`
                : ` | MTM Exit: ₹${trailPrice}`)
            );

            await sendTelegram(buildEntryMessage(signal, activeSignal, optionChain));

            // ← Write JSON for Python paper engine AFTER sending Node alert
            writeSignalJSON(signal, activeSignal, optionChain);

            saveToJournal({
              event      : 'ENTRY',
              score      : signal.totalScore,
              signal     : signal.signal,
              confidence : signal.confidence,
              ...activeSignal,
              spotPrice,
              vix        : vixData?.last,
            });
            console.log('✅ Entry alert sent!');
          }
        }
        }
      }
    } catch (err) {
      console.error('❌ Loop error:', err.message);
    }

    // ── CHECK 2: Market close BEFORE sleeping ──
    if (!isMarketOpen()) {
      console.log('🏁 Market closed — breaking loop (pre-sleep check).');
      break;
    }
    console.log('⏳ Next check in 60 seconds...');
    await sleep(60000);
  }

  // ── Market Close ─────────────────────────────────────────────────────────────
  console.log('🏁 Market closed — Ravikiran BOT shutting down.');
  if (activeSignal) {
    console.log('⏰ 3:15 PM — Active trade open. Sending MARKET CLOSE EXIT alert...');
    await sendTelegram(buildMarketCloseMessage(activeSignal));
    saveToJournal({
      event: 'MARKET_CLOSE_EXIT', ...activeSignal, spotPrice: null,
    });
    clearSignalJSON();   // ← Python engine stops tracking
    console.log('✅ Market close exit alert sent.');
    activeSignal = null;
  } else {
    console.log('✅ No active trade at market close — no alert needed.');
  }
  process.exit(0);
}

main().catch(err => {
  console.error('❌ Fatal:', err);
  process.exit(1);
});
