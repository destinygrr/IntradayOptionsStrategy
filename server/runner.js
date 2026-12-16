// server/runner.js
// Ravikiran BOT — Main Entry Point
// Single job that loops every 60 seconds from 9:15 AM to 3:15 PM IST
'use strict';

const upstoxService                 = require('./upstoxService');
const signalEngine                  = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                         = require('https');

// ─── Sleep helper ─────────────────────────────────────────────────────────────
const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));

// ─── Round spot to nearest 50 → TRUE ATM strike ──────────────────────────────
function getATMStrike(spot) {
  return Math.round(spot / 50) * 50;
}

// ─── IST time helper ──────────────────────────────────────────────────────────
function getISTDate() {
  return new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
}

// ─── Market Hours Check ───────────────────────────────────────────────────────
function isMarketOpen() {
  const ist  = getISTDate();
  const day  = ist.getDay();
  const hour = ist.getHours();
  const min  = ist.getMinutes();
  const time = hour * 100 + min;

  console.log(`🕐 IST check: day=${day} time=${time}`);

  if (day === 0 || day === 6)  return false;  // Weekend
  if (time < 915)              return false;  // Before 9:15 AM
  if (time >= 1515)            return false;  // After 3:15 PM
  return true;
}

// ─── Telegram Sender ──────────────────────────────────────────────────────────
function sendTelegram(message) {
  return new Promise((resolve, reject) => {
    const token   = process.env.TELEGRAM_BOT_TOKEN;
    const chat_id = process.env.TELEGRAM_CHAT_ID;
    if (!token || !chat_id) {
      console.warn('⚠️  Telegram credentials missing — skipping alert.');
      return resolve();
    }
    const body = JSON.stringify({ chat_id, text: message, parse_mode: 'HTML' });
    const req = https.request({
      hostname : 'api.telegram.org',
      path     : `/bot${token}/sendMessage`,
      method   : 'POST',
      headers  : {
        'Content-Type'   : 'application/json',
        'Content-Length' : Buffer.byteLength(body),
      },
    }, (res) => {
      let data = '';
      res.on('data', chunk => data += chunk);
      res.on('end',  ()    => resolve(data));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

// ─── Build Telegram Message ───────────────────────────────────────────────────
function buildMessage(signal) {
  const ist     = getISTDate();
  const timeStr = ist.toLocaleTimeString('en-IN', {
    hour   : '2-digit',
    minute : '2-digit',
    hour12 : true,
  });

  const score     = signal.totalScore;
  const scoreSign = score > 0 ? `+${score}` : `${score}`;
  const stars     = signal.confidence === 'HIGH' ? '⭐⭐' : '⭐';

  const spot      = signal.spotPrice || 0;
  const atmStrike = getATMStrike(spot);
  const optType   = score > 0 ? 'CE' : 'PE';

  const rec     = signal.strikeRecommendation?.intraday || {};
  const premium = rec.premium ?? null;

  // ── SL = 15% loss ──
  const LOT_SIZE   = 65;
  const TRAIL_MTM  = 1000;
  const TARGET_PCT = 0.20;
  const ATM_DELTA  = 0.5;

  const slPrice       = typeof premium === 'number'
                        ? parseFloat((premium * 0.85).toFixed(2))
                        : null;
  const slPremiumDrop = typeof premium === 'number' && slPrice !== null
                        ? parseFloat((premium - slPrice).toFixed(2))
                        : null;
  const slSpotMove    = slPremiumDrop !== null
                        ? Math.round(slPremiumDrop / ATM_DELTA)
                        : null;
  const slDirection   = optType === 'PE' ? +1 : -1;
  const slSpotPrice   = slSpotMove !== null
                        ? (atmStrike + (slDirection * slSpotMove)).toLocaleString('en-IN')
                        : null;
  const slPrem        = slPrice !== null
                        ? `₹${slPrice} (15% loss on ₹${premium})`
                        : 'N/A';

  // ── Target = 20% profit ──
  const targetPrice = typeof premium === 'number'
                      ? parseFloat((premium * (1 + TARGET_PCT)).toFixed(2))
                      : null;
  const targetPremiumMove = typeof premium === 'number'
                      ? (premium * TARGET_PCT)
                      : null;
  const targetSpotMove    = targetPremiumMove !== null
                      ? Math.round(targetPremiumMove / ATM_DELTA)
                      : null;
  const targetDirection   = optType === 'PE' ? -1 : +1;
  const targetSpotPrice   = targetSpotMove !== null
                      ? (atmStrike + (targetDirection * targetSpotMove)).toLocaleString('en-IN')
                      : null;

  // ── Trail = ₹1000 MTM on 65 lot ──
  const trailTriggerPrice = typeof premium === 'number'
                      ? parseFloat((premium + (TRAIL_MTM / LOT_SIZE)).toFixed(2))
                      : null;
  const trailPremiumMove  = TRAIL_MTM / LOT_SIZE;
  const trailSpotMove     = Math.round(trailPremiumMove / ATM_DELTA);
  const trailSpotPrice    = typeof premium === 'number'
                      ? (atmStrike + (targetDirection * trailSpotMove)).toLocaleString('en-IN')
                      : null;

  // ── Rule breakdown ──
  const r   = signal.ruleResults || [];
  const fmt = (val) => {
    if (val === undefined || val === null) return 'N/A';
    return val > 0 ? `+${val}` : `${val}`;
  };

  const vixVal  = signal.marketSnapshot?.vix?.value ?? 'N/A';
  const spotStr = spot
                  ? `₹${Number(spot).toLocaleString('en-IN')}`
                  : 'N/A';

  return `🎯 <b>Ravikiran BOT</b>
━━━━━━━━━━━━━━━━━━━━━━━
Signal     : <b>${signal.signal}</b>
Confidence : ${signal.confidence} ${stars}
Score      : ${scoreSign} / 10
━━━━━━━━━━━━━━━━━━━━━━━
Spot Price : ${spotStr}
Strike     : ${atmStrike} ${optType} (ATM)
Premium    : ${typeof premium === 'number' ? `₹${premium}` : 'N/A'}
━━━━━━━━━━━━━━━━━━━━━━━
Stop Loss  : ${slPrem}
            📍 Spot SL    : ${slSpotPrice ?? 'N/A'} (${slSpotMove ?? '?'} pts)
            Exit if premium ₹${slPrice ?? 'N/A'} OR spot hits ${slSpotPrice ?? 'N/A'}
━━━━━━━━━━━━━━━━━━━━━━━
Target     : ₹${targetPrice ?? 'N/A'} (20% profit on ₹${premium})
            📍 Spot target : ${targetSpotPrice ?? 'N/A'} (${targetSpotMove ?? '?'} pts)
─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─
Trail SL   : When premium hits ₹${trailTriggerPrice ?? 'N/A'} (₹1,000 MTM / 65 lot)
            📍 Spot trail  : ${trailSpotPrice ?? 'N/A'} (${trailSpotMove ?? '?'} pts)
            → Move SL to entry ₹${premium} at that point
            → Exit fully at 20% target
━━━━━━━━━━━━━━━━━━━━━━━
📊 Rule Breakdown:
PCR        : ${fmt(r[0]?.score)}  (${r[0]?.value ?? ''})
Max Pain   : ${fmt(r[1]?.score)}  (${r[1]?.value ?? ''})
OI S/R     : ${fmt(r[2]?.score)}  (${r[2]?.value ?? ''})
Change OI  : ${fmt(r[3]?.score)}  (${r[3]?.value ?? ''})
IV Skew    : ${fmt(r[4]?.score)}  (${r[4]?.value ?? ''})
VIX        : ${fmt(r[5]?.score)}  (VIX: ${vixVal})
Vol-OI     : ${fmt(r[6]?.score)}  (${r[6]?.value ?? ''})
━━━━━━━━━━━━━━━━━━━━━━━
⏰ Time    : ${timeStr} IST
⚠️ Exit by 3:15 PM IST
📌 Manual Execution Only`;
}

// ─── Single signal run ────────────────────────────────────────────────────────
async function runOnce() {
  try {
    const [spotPrice, optionChain, vixRaw] = await Promise.all([
      upstoxService.getSpotPrice(),
      upstoxService.getOptionChain('NSE_INDEX|Nifty 50'),
      upstoxService.getVIX(),
    ]);

    const vixData = typeof vixRaw === 'number'
      ? { last: vixRaw, percentChange: 0 }
      : (vixRaw || null);

    console.log(`📈 Spot: ₹${spotPrice} | ATM: ${getATMStrike(spotPrice)} | VIX: ${vixData?.last ?? 'N/A'}`);

    const signal   = signalEngine.generateSignal(optionChain, vixData, 'Nifty 50');
    const absScore = Math.abs(signal.totalScore);

    console.log(`🧠 Score: ${signal.totalScore} | Signal: ${signal.signal} | Confidence: ${signal.confidence}`);

    if (absScore < 3) {
      console.log(`📭 Score ${signal.totalScore} below ±3 — no alert.`);
      return;
    }

    const message = buildMessage(signal);
    console.log('📨 Sending Telegram alert...');
    await sendTelegram(message);
    console.log('✅ Telegram alert sent!');

    const rec       = signal.strikeRecommendation?.intraday || {};
    const atmStrike = getATMStrike(spotPrice);
    const entries   = readJournal();
    entries.push({
      timestamp  : getISTDate().toISOString(),
      score      : signal.totalScore,
      signal     : signal.signal,
      confidence : signal.confidence,
      atmStrike,
      type       : signal.totalScore > 0 ? 'CE' : 'PE',
      premium    : rec.premium   ?? null,
      spotPrice,
      vix        : vixData?.last ?? null,
    });
    writeJournal(entries);
    console.log('📒 Signal saved to journal.');

  } catch (err) {
    console.error('❌ runOnce failed:', err.message);
  }
}

// ─── MAIN LOOP ────────────────────────────────────────────────────────────────
async function main() {
  console.log('🤖 Ravikiran BOT — loop started');

  // Wait for market to open if started early
  while (!isMarketOpen()) {
    const ist  = getISTDate();
    const day  = ist.getDay();
    if (day === 0 || day === 6) {
      console.log('🕐 Weekend — exiting.');
      process.exit(0);
    }
    const hour = ist.getHours();
    const min  = ist.getMinutes();
    const time = hour * 100 + min;
    if (time >= 1515) {
      console.log('🕐 Market already closed for today — exiting.');
      process.exit(0);
    }
    console.log('⏳ Market not open yet — waiting 30 seconds...');
    await sleep(30000);
  }

  // Main loop — runs every 60 seconds until market closes
  while (isMarketOpen()) {
    console.log('\n─────────────────────────────────');
    await runOnce();
    console.log('⏳ Waiting 60 seconds for next run...');
    await sleep(60000);
  }

  console.log('🏁 Market closed at 3:15 PM IST — Ravikiran BOT shutting down.');
  process.exit(0);
}

main().catch(err => {
  console.error('❌ Fatal error:', err);
  process.exit(1);
});
