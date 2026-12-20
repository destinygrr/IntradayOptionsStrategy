// server/runner.js
// Ravikiran BOT — Main Entry Point
// Single job — loops every 60s — sends max 4 alerts per trade
'use strict';
const upstoxService                 = require('./upstoxService');
const signalEngine                  = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                         = require('https');

// ─── Constants ────────────────────────────────────────────────────────────────
const LOT_SIZE   = 65;
const TRAIL_MTM  = 1150;
const TARGET_PCT = 0.20;
const SL_PCT     = 0.15;
// NOTE: ATM_DELTA removed — delta is now fetched LIVE from Upstox option chain

// ─── Active trade state (in-memory) ──────────────────────────────────────────
let activeSignal = null;
// activeSignal shape:
// {
//   direction    : 'CE' | 'PE'
//   atmStrike    : number
//   entryPremium : number
//   entrySpot    : number    ← live spot price at entry
//   entryDelta   : number    ← live delta at entry from Upstox option chain
//   slPrice      : number
//   trailPrice   : number
//   targetPrice  : number
//   trailHit     : boolean
//   entryTime    : string
// }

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

// ─── Get live premium for a specific strike+type from option chain ────────────
function getLivePremium(optionChain, strike, type) {
  const rows = optionChain?.filtered?.data || [];
  const row  = rows.find(r => r.strikePrice === strike);
  if (!row) return null;
  return row[type]?.lastPrice ?? null;
}

// ─── Get live delta for a specific strike+type from option chain ──────────────
// PE delta is negative in raw form — we use Math.abs() for point calculations
function getLiveDelta(optionChain, strike, type) {
  const rows = optionChain?.filtered?.data || [];
  const row  = rows.find(r => r.strikePrice === strike);
  if (!row) return null;
  const raw = row[type]?.delta ?? null;
  if (raw === null || raw === 0) return null;
  return Math.abs(raw);
}

// ─── Get Support/Resistance from HIGHEST CHANGE IN OI (intraday dynamic) ─────
// Highest Change in CE OI strike = fresh intraday Resistance
// Highest Change in PE OI strike = fresh intraday Support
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

// ─── Telegram sender ──────────────────────────────────────────────────────────
function sendTelegram(message) {
  return new Promise((resolve, reject) => {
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
// FIX 1: Uses live entryDelta (not hardcoded 0.5)
// FIX 2: Uses entrySpot as base (not atmStrike)
// FIX 3: Spot levels labeled ≈ Approx (delta is an approximation)
// FIX 4: S/R from highest Change in OI (intraday dynamic)
// FIX 5: Shows 1 Lot Cost next to entry premium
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

  // 1 Lot Cost
  const lotCost = Math.round(premium * LOT_SIZE).toLocaleString('en-IN');

  // Direction multiplier
  // CE: target ABOVE spot, SL BELOW spot
  // PE: target BELOW spot, SL ABOVE spot
  const dir = optType === 'CE' ? 1 : -1;

  // SL levels
  const slPrice   = parseFloat((premium * (1 - SL_PCT)).toFixed(2));
  const slDrop    = parseFloat((premium * SL_PCT).toFixed(2));
  const slPts     = delta > 0 ? Math.round(slDrop / delta) : 0;
  const slSpot    = Math.round(spot - dir * slPts);

  // Target levels
  const targetPrice = parseFloat((premium * (1 + TARGET_PCT)).toFixed(2));
  const tgtGain     = parseFloat((premium * TARGET_PCT).toFixed(2));
  const tgtPts      = delta > 0 ? Math.round(tgtGain / delta) : 0;
  const tgtSpot     = Math.round(spot + dir * tgtPts);

  // Trail levels
  const trailPrice  = parseFloat((premium + TRAIL_MTM / LOT_SIZE).toFixed(2));
  const trailGain   = parseFloat((TRAIL_MTM / LOT_SIZE).toFixed(2));
  const trailPts    = delta > 0 ? Math.round(trailGain / delta) : 0;
  const trailSpot   = Math.round(spot + dir * trailPts);

  // S/R from highest Change in OI (intraday dynamic — not total OI)
  const { supportStrike, resistanceStrike } = getSupportResistance(optionChain);

  const r   = signal.ruleResults || [];
  const fmt = v => v == null ? 'N/A' : (v > 0 ? `+${v}` : `${v}`);
  const vix = signal.marketSnapshot?.vix?.value ?? 'N/A';

  return `🎯 <b>Ravikiran BOT — ENTRY SIGNAL</b>
━━━━━━━━━━━━━━━━━━━━━━━
Signal     : <b>${signal.signal}</b>
Confidence : ${signal.confidence} ${stars}
Score      : ${scoreSign} / 10
━━━━━━━━━━━━━━━━━━━━━━━
Spot Price : ₹${Number(spot).toLocaleString('en-IN')}
Strike     : ${atmStrike} ${optType} (ATM)
Premium    : ₹${premium}  │  1 Lot Cost: ₹${lotCost}
Delta      : ${delta.toFixed(3)} (live from Upstox)
━━━━━━━━━━━━━━━━━━━━━━━
Stop Loss  : ₹${slPrice} (15% loss on ₹${premium})
            📍 ≈ Approx Spot SL    : ${slSpot.toLocaleString('en-IN')} (${slPts} pts)
            Exit if premium ₹${slPrice} OR spot ≈ ${slSpot.toLocaleString('en-IN')}
━━━━━━━━━━━━━━━━━━━━━━━
Target     : ₹${targetPrice} (20% profit on ₹${premium})
            📍 ≈ Approx Spot Target : ${tgtSpot.toLocaleString('en-IN')} (${tgtPts} pts)
─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─
Trail SL   : When premium hits ₹${trailPrice} (₹1,150 MTM / 65 lot)
            📍 ≈ Approx Spot Trail  : ${trailSpot.toLocaleString('en-IN')} (${trailPts} pts)
            → Move SL to entry ₹${premium} at that point
            → Exit fully at 20% target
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

// ─── Build TRAIL alert ────────────────────────────────────────────────────────
function buildTrailMessage(active, currentPremium) {
  return `🟡 <b>Ravikiran BOT — TRAIL SL ACTIVATED</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Current Premium: ₹${currentPremium}
MTM Profit     : ₹${((currentPremium - active.entryPremium) * LOT_SIZE).toFixed(0)} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
✅ ACTION : Move SL to entry ₹${active.entryPremium}
            (No loss possible now!)
Target still    : ₹${active.targetPrice} (20%)
━━━━━━━━━━━━━━━━━━━━━━━
⏰ Time    : ${getISTTimeStr()} IST
📌 Manual Execution Only`;
}

// ─── Build TARGET alert ───────────────────────────────────────────────────────
function buildTargetMessage(active, currentPremium) {
  const profit = ((currentPremium - active.entryPremium) * LOT_SIZE).toFixed(0);
  return `🟢 <b>Ravikiran BOT — TARGET HIT! EXIT NOW</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Exit Premium   : ₹${currentPremium}
━━━━━━━━━━━━━━━━━━━━━━━
✅ 20% TARGET HIT!
MTM Profit     : ₹${profit} (${LOT_SIZE} lot)
━━━━━━━━━━━━━━━━━━━━━━━
📌 EXIT TRADE NOW
⏰ Time    : ${getISTTimeStr()} IST`;
}

// ─── Build SL alert ───────────────────────────────────────────────────────────
function buildSLMessage(active, currentPremium) {
  const loss   = ((active.entryPremium - currentPremium) * LOT_SIZE).toFixed(0);
  const slType = active.trailHit ? 'TRAIL SL' : 'STOP LOSS';
  return `🔴 <b>Ravikiran BOT — ${slType} HIT! EXIT NOW</b>
━━━━━━━━━━━━━━━━━━━━━━━
Strike     : ${active.atmStrike} ${active.direction} (ATM)
━━━━━━━━━━━━━━━━━━━━━━━
Entry Premium  : ₹${active.entryPremium}
Exit Premium   : ₹${currentPremium}
SL Level       : ₹${active.slPrice}
━━━━━━━━━━━━━━━━━━━━━━━
❌ STOP LOSS HIT!
MTM Loss       : ₹${loss} (${LOT_SIZE} lot)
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

  // ── Wait for market to open ──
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

  // ── Main trading loop ──
  // FIX: while(true) with explicit break at TWO places
  // This ensures 3:15 PM exit alert fires IMMEDIATELY without waiting for sleep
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
        const livePremium = getLivePremium(optionChain, activeSignal.atmStrike, activeSignal.direction);
        console.log(`👁️  Monitoring: ${activeSignal.atmStrike} ${activeSignal.direction} | Live: ₹${livePremium} | SL: ₹${activeSignal.slPrice} | Target: ₹${activeSignal.targetPrice}`);

        if (livePremium === null) {
          console.log('⚠️  Could not fetch live premium — skipping this tick.');
        } else {
          // Check TARGET hit
          if (livePremium >= activeSignal.targetPrice) {
            console.log(`🟢 TARGET HIT! ₹${livePremium} ≥ ₹${activeSignal.targetPrice}`);
            await sendTelegram(buildTargetMessage(activeSignal, livePremium));
            saveToJournal({ event: 'TARGET', ...activeSignal, exitPremium: livePremium, spotPrice });
            activeSignal = null;

          // Check SL hit
          } else if (livePremium <= activeSignal.slPrice) {
            console.log(`🔴 SL HIT! ₹${livePremium} ≤ ₹${activeSignal.slPrice}`);
            await sendTelegram(buildSLMessage(activeSignal, livePremium));
            saveToJournal({ event: 'SL_HIT', ...activeSignal, exitPremium: livePremium, spotPrice });
            activeSignal = null;

          // Check TRAIL trigger (only once)
          } else if (!activeSignal.trailHit && livePremium >= activeSignal.trailPrice) {
            console.log(`🟡 TRAIL HIT! ₹${livePremium} ≥ ₹${activeSignal.trailPrice}`);
            await sendTelegram(buildTrailMessage(activeSignal, livePremium));
            activeSignal.slPrice  = activeSignal.entryPremium; // Move SL to entry
            activeSignal.trailHit = true;
            saveToJournal({ event: 'TRAIL', ...activeSignal, currentPremium: livePremium, spotPrice });

          } else {
            console.log(`📊 Trade active — no trigger. Premium: ₹${livePremium}`);
          }
        }

      // ── CASE 2: No active trade → look for new signal ──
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

          // Fetch live delta — fallback to 0.5 only if Upstox returns nothing
          const rawDelta     = getLiveDelta(optionChain, atmStrike, optType);
          const entryDelta   = rawDelta ?? 0.5;
          console.log(`   Delta: ${entryDelta}${rawDelta ? ' (live)' : ' (fallback 0.5)'}`);

          if (!entryPremium) {
            console.log('⚠️  Could not get entry premium — skipping.');
          } else {
            const slPrice     = parseFloat((entryPremium * (1 - SL_PCT)).toFixed(2));
            const trailPrice  = parseFloat((entryPremium + TRAIL_MTM / LOT_SIZE).toFixed(2));
            const targetPrice = parseFloat((entryPremium * (1 + TARGET_PCT)).toFixed(2));

            activeSignal = {
              direction    : optType,
              atmStrike,
              entryPremium,
              entrySpot    : spotPrice,   // ← live spot at entry
              entryDelta,                 // ← live delta at entry
              slPrice,
              trailPrice,
              targetPrice,
              trailHit     : false,
              entryTime    : getISTTimeStr(),
            };

            console.log(`📨 NEW SIGNAL! Entry: ₹${entryPremium} | Delta: ${entryDelta} | SL: ₹${slPrice} | Trail: ₹${trailPrice} | Target: ₹${targetPrice}`);
            await sendTelegram(buildEntryMessage(signal, activeSignal, optionChain));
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
    } catch (err) {
      console.error('❌ Loop error:', err.message);
    }

    // ── CHECK 2: Market close BEFORE sleeping ──
    // This prevents sleeping 60s after market closes
    if (!isMarketOpen()) {
      console.log('🏁 Market closed — breaking loop (pre-sleep check).');
      break;
    }

    console.log('⏳ Next check in 60 seconds...');
    await sleep(60000);
  }

  // ── Market Close — send exit alert if trade still open ──────────────────────
  console.log('🏁 Market closed — Ravikiran BOT shutting down.');
  if (activeSignal) {
    console.log('⏰ 3:15 PM — Active trade open. Sending MARKET CLOSE EXIT alert...');
    await sendTelegram(buildMarketCloseMessage(activeSignal));
    saveToJournal({ event: 'MARKET_CLOSE_EXIT', ...activeSignal, spotPrice: null });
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
