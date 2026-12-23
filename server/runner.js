// server/runner.js
// Ravikiran BOT — Main Entry Point
// Single job — loops every 60s — sends max 4 alerts per trade
'use strict';

const upstoxService                 = require('./upstoxService');
const signalEngine                  = require('./services/signalEngine');
const { readJournal, writeJournal } = require('./services/journalStore');
const https                         = require('https');
const fs                            = require('fs');
const path                          = require('path');

// ─── Constants ────────────────────────────────────────────────────────────────
const LOT_SIZE   = 65;
const TRAIL_MTM  = 1150;
const TARGET_PCT = 0.20;
const SL_PCT     = 0.15;

// ─── Active trade state (in-memory) ──────────────────────────────────────────
let activeSignal = null;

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
      expiry           : signal.marketSnapshot?.expiry || null,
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
  const slPrice   = parseFloat((premium * (1 - SL_PCT)).toFixed(2));
  const slDrop    = parseFloat((premium * SL_PCT).toFixed(2));
  const slPts     = delta > 0 ? Math.round(slDrop / delta) : 0;
  const slSpot    = Math.round(spot - dir * slPts);
  const targetPrice = parseFloat((premium * (1 + TARGET_PCT)).toFixed(2));
  const tgtGain     = parseFloat((premium * TARGET_PCT).toFixed(2));
  const tgtPts      = delta > 0 ? Math.round(tgtGain / delta) : 0;
  const tgtSpot     = Math.round(spot + dir * tgtPts);
  const trailPrice  = parseFloat((premium + TRAIL_MTM / LOT_SIZE).toFixed(2));
  const trailGain   = parseFloat((TRAIL_MTM / LOT_SIZE).toFixed(2));
  const trailPts    = delta > 0 ? Math.round(trailGain / delta) : 0;
  const trailSpot   = Math.round(spot + dir * trailPts);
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
        console.log(
          `👁️  Monitoring: ${activeSignal.atmStrike} ${activeSignal.direction}` +
          ` | Live: ₹${livePremium} | SL: ₹${activeSignal.slPrice}` +
          ` | Target: ₹${activeSignal.targetPrice}`
        );

        if (livePremium === null) {
          console.log('⚠️  Could not fetch live premium — skipping this tick.');
        } else {
          if (livePremium >= activeSignal.targetPrice) {
            console.log(`🟢 TARGET HIT! ₹${livePremium} ≥ ₹${activeSignal.targetPrice}`);
            await sendTelegram(buildTargetMessage(activeSignal, livePremium));
            saveToJournal({
              event: 'TARGET', ...activeSignal,
              exitPremium: livePremium, spotPrice,
            });
            clearSignalJSON();   // ← Python engine stops tracking
            activeSignal = null;

          } else if (livePremium <= activeSignal.slPrice) {
            console.log(`🔴 SL HIT! ₹${livePremium} ≤ ₹${activeSignal.slPrice}`);
            await sendTelegram(buildSLMessage(activeSignal, livePremium));
            saveToJournal({
              event: 'SL_HIT', ...activeSignal,
              exitPremium: livePremium, spotPrice,
            });
            clearSignalJSON();   // ← Python engine stops tracking
            activeSignal = null;

          } else if (!activeSignal.trailHit && livePremium >= activeSignal.trailPrice) {
            console.log(`🟡 TRAIL HIT! ₹${livePremium} ≥ ₹${activeSignal.trailPrice}`);
            await sendTelegram(buildTrailMessage(activeSignal, livePremium));
            activeSignal.slPrice  = activeSignal.entryPremium;
            activeSignal.trailHit = true;
            saveToJournal({
              event: 'TRAIL', ...activeSignal,
              currentPremium: livePremium, spotPrice,
            });
            // Note: JSON file NOT cleared on trail — trade still open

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
          const rawDelta     = getLiveDelta(optionChain, atmStrike, optType);
          const entryDelta   = rawDelta ?? 0.5;
          console.log(
            `   Delta: ${entryDelta}${rawDelta ? ' (live)' : ' (fallback 0.5)'}`
          );

          if (!entryPremium) {
            console.log('⚠️  Could not get entry premium — skipping.');
          } else {
            const slPrice     = parseFloat((entryPremium * (1 - SL_PCT)).toFixed(2));
            const trailPrice  = parseFloat(
              (entryPremium + TRAIL_MTM / LOT_SIZE).toFixed(2)
            );
            const targetPrice = parseFloat((entryPremium * (1 + TARGET_PCT)).toFixed(2));

            activeSignal = {
              direction    : optType,
              atmStrike,
              entryPremium,
              entrySpot    : spotPrice,
              entryDelta,
              slPrice,
              trailPrice,
              targetPrice,
              trailHit     : false,
              entryTime    : getISTTimeStr(),
            };

            console.log(
              `📨 NEW SIGNAL! Entry: ₹${entryPremium} | Delta: ${entryDelta}` +
              ` | SL: ₹${slPrice} | Trail: ₹${trailPrice} | Target: ₹${targetPrice}`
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
