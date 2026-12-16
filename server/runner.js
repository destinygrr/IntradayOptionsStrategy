// server/runner.js
// Ravikiran BOT — Main Entry Point
// Runs every minute via GitHub Actions
'use strict';

const upstoxService             = require('./upstoxService');
const signalEngine              = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                     = require('https');

// ─── Telegram Sender ────────────────────────────────────────────────────────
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

// ─── Market Hours Check (IST = UTC+5:30) ───────────────────────────────────
function isMarketOpen() {
  const now = new Date();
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

// ─── Build Telegram Message ─────────────────────────────────────────────────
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
  const rec       = signal.strikeRecommendation?.intraday || {};
  const strike    = rec.strike    ?? 'N/A';
  const optType   = rec.optionType ?? (score > 0 ? 'CE' : 'PE');
  const premium   = rec.premium   ?? null;
  const slPrem    = typeof premium === 'number'
                    ? `₹${(premium * 0.70).toFixed(2)} (30% of ₹${premium})`
                    : 'N/A';
  const rm         = signal.riskManagement || {};
  const slText     = rm.stopLoss ?? 'N/A';
  const targetText = rm.target   ?? 'N/A';
  const r   = signal.ruleResults || [];
  const fmt = (val) => {
    if (val === undefined || val === null) return 'N/A';
    return val > 0 ? `+${val}` : `${val}`;
  };
  const vixVal  = signal.marketSnapshot?.vix?.value ?? 'N/A';
  const spotStr = signal.spotPrice
                  ? `₹${Number(signal.spotPrice).toLocaleString('en-IN')}`
                  : 'N/A';

  return `🎯 <b>Ravikiran BOT</b>
━━━━━━━━━━━━━━━━━━━━━━━
Signal     : <b>${signal.signal}</b>
Confidence : ${signal.confidence} ${stars}
Score      : ${scoreSign} / 10
━━━━━━━━━━━━━━━━━━━━━━━
Spot Price : ${spotStr}
Strike     : ${strike} ${optType} (ATM)
Premium    : ${typeof premium === 'number' ? `₹${premium}` : 'N/A'}
━━━━━━━━━━━━━━━━━━━━━━━
Stop Loss  : ${slPrem}
            ${slText}
Target     : ${targetText}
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

// ─── MAIN ───────────────────────────────────────────────────────────────────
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

  console.log(`📈 Spot: ₹${spotPrice} | VIX: ${vixData?.last ?? 'N/A'}`);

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
  const rec     = signal.strikeRecommendation?.intraday || {};
  const entries = readJournal();
  entries.push({
    timestamp  : new Date(Date.now() + (5.5 * 60 * 60 * 1000)).toISOString(),
    score      : signal.totalScore,
    signal     : signal.signal,
    confidence : signal.confidence,
    strike     : rec.strike      ?? null,
    type       : rec.optionType  ?? null,
    premium    : rec.premium     ?? null,
    spotPrice,
    vix        : vixData?.last   ?? null,
  });
  writeJournal(entries);
  console.log('📒 Signal saved to journal.');

  process.exit(0);
}

main().catch(err => {
  console.error('❌ Runner crashed:', err);
  process.exit(1);
});
