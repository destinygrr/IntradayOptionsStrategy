// server/runner.js
// Ravikiran BOT — Main Entry Point
// Runs every minute via GitHub Actions
'use strict';

const upstoxService                 = require('./upstoxService');
const signalEngine                  = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                         = require('https');

// ─── Round spot to nearest 50 → TRUE ATM strike ──────────────────────────────
function getATMStrike(spot) {
  return Math.round(spot / 50) * 50;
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

// ─── Market Hours Check (IST = UTC+5:30) ─────────────────────────────────────
function isMarketOpen() {
  const now  = new Date();
  const ist  = new Date(now.getTime() + (5.5 * 60 * 60 * 1000));
  const day  = ist.getUTCDay();
  const hour = ist.getUTCHours();
  const min  = ist.getUTCMinutes();
  const time = hour * 100 + min;
  if (day === 0 || day === 6) return false;
  if (time < 915)             return false;
  if (time >= 1515)           return false;
  return true;
}

// ─── Build Telegram Message ───────────────────────────────────────────────────
function buildMessage(signal) {
  const nowIST  = new Date(Date.now() + (5.5 * 60 * 60 * 1000));
  const timeStr = nowIST.toLocaleTimeString('en-IN', {
    hour    : '2-digit',
    minute  : '2-digit',
    hour12  : true,
    timeZone: 'Asia/Kolkata',
  });

  const score     = signal.totalScore;
  const scoreSign = score > 0 ? `+${score}` : `${score}`;
  const stars     = signal.confidence === 'HIGH' ? '⭐⭐' : '⭐';

  // TRUE ATM = spot rounded to nearest 50
  const spot      = signal.spotPrice || 0;
  const atmStrike = getATMStrike(spot);
  const optType   = score > 0 ? 'CE' : 'PE';

  // Premium from signalEngine
  const rec     = signal.strikeRecommendation?.intraday || {};
  const premium = rec.premium ?? null;

  // SL = 15% loss → premium drops to 85% of entry
  const slPrice = typeof premium === 'number'
                  ? parseFloat((premium * 0.85).toFixed(2))
                  : null;
  const slPrem  = slPrice !== null
                  ? `₹${slPrice} (15% loss on ₹${premium})`
                  : 'N/A';

  // ── Target & Trail calculations ──
  const LOT_SIZE   = 65;      // Nifty lot size = 65 units
  const TRAIL_MTM  = 1000;    // Trail SL when MTM profit ≥ ₹1000
  const TARGET_PCT = 0.20;    // Target = 20% profit
  const ATM_DELTA  = 0.5;     // ATM delta approximation

  // Premium levels
  const targetPrice = typeof premium === 'number'
                      ? parseFloat((premium * (1 + TARGET_PCT)).toFixed(2))
                      : null;

  // ₹1000 MTM ÷ 65 units = ₹15.38 per unit needed to trail
  const trailTriggerPrice = typeof premium === 'number'
                      ? parseFloat((premium + (TRAIL_MTM / LOT_SIZE)).toFixed(2))
                      : null;

  // Spot price levels using ATM delta (0.5)
  // Spot move needed = Premium move ÷ 0.5 = Premium move × 2
  // For PE → spot goes DOWN. For CE → spot goes UP.
  const direction = optType === 'PE' ? -1 : +1;

  const trailPremiumMove  = typeof premium === 'number' ? (TRAIL_MTM / LOT_SIZE)       : null;
  const targetPremiumMove = typeof premium === 'number' ? (premium * TARGET_PCT)        : null;

  const trailSpotMove  = trailPremiumMove  !== null ? Math.round(trailPremiumMove  / ATM_DELTA) : null;
  const targetSpotMove = targetPremiumMove !== null ? Math.round(targetPremiumMove / ATM_DELTA) : null;

  const trailSpotPrice  = trailSpotMove  !== null
                          ? (atmStrike + (direction * trailSpotMove)).toLocaleString('en-IN')
                          : null;
  const targetSpotPrice = targetSpotMove !== null
                          ? (atmStrike + (direction * targetSpotMove)).toLocaleString('en-IN')
                          : null;

  // Rule breakdown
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
            Exit if premium falls to ₹${slPrice ?? 'N/A'}
━━━━━━━━━━━━━━━━━━━━━━━
Target     : ₹${targetPrice ?? 'N/A'} (20% profit on ₹${premium})
            📍 Spot target : ${targetSpotPrice ?? 'N/A'} (${targetSpotMove ?? '?'} pts move)
─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─
Trail SL   : When premium hits ₹${trailTriggerPrice ?? 'N/A'} (₹1,000 MTM / 65 lot)
            📍 Spot trail  : ${trailSpotPrice ?? 'N/A'} (${trailSpotMove ?? '?'} pts move)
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
⚠️ Exit by 3:15 PM
📌 Manual Execution Only`;
}

// ─── MAIN ────────────────────────────────────────────────────────────────────
async function main() {
  console.log('🤖 Ravikiran BOT — runner started');

  if (!isMarketOpen()) {
    console.log('🕐 Market is closed. Nothing to do. Exiting.');
    process.exit(0);
  }

  console.log('✅ Market is open. Fetching live data from Upstox...');

  // 1. Fetch live data
  const [spotPrice, optionChain, vixRaw] = await Promise.all([
    upstoxService.getSpotPrice(),
    upstoxService.getOptionChain('NSE_INDEX|Nifty 50'),
    upstoxService.getVIX(),
  ]);

  const vixData = typeof vixRaw === 'number'
    ? { last: vixRaw, percentChange: 0 }
    : (vixRaw || null);

  console.log(`📈 Spot: ₹${spotPrice} | ATM: ${getATMStrike(spotPrice)} | VIX: ${vixData?.last ?? 'N/A'}`);

  // 2. Run signal engine
  const signal = signalEngine.generateSignal(optionChain, vixData, 'Nifty 50');
  console.log(`🧠 Score: ${signal.totalScore} | Signal: ${signal.signal} | Confidence: ${signal.confidence}`);

  // 3. Check threshold (±3)
  const absScore = Math.abs(signal.totalScore);
  if (absScore < 3) {
    console.log(`📭 Score ${signal.totalScore} is below ±3 threshold. No alert sent.`);
    process.exit(0);
  }

  // 4. Send Telegram alert
  const message = buildMessage(signal);
  console.log('📨 Sending Telegram alert...');
  await sendTelegram(message);
  console.log('✅ Telegram alert sent!');

  // 5. Save to journal
  const rec       = signal.strikeRecommendation?.intraday || {};
  const atmStrike = getATMStrike(spotPrice);
  const entries   = readJournal();
  entries.push({
    timestamp  : new Date(Date.now() + (5.5 * 60 * 60 * 1000)).toISOString(),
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

  process.exit(0);
}

main().catch(err => {
  console.error('❌ Runner crashed:', err);
  process.exit(1);
});
