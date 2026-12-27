/**
 * runner.js
 * ─────────
 * Ravikiran BOT — Node.js Signal Runner
 *
 * SIGNAL_ONLY_MODE=true  → Runs signal loop, writes JSON, NO Telegram alerts (paper-only.yml)
 * SIGNAL_ONLY_MODE=false → Full mode — signals + Telegram alerts (nifty-signals.yml)
 *
 * signalEngine.js is NEVER touched.
 */

const path         = require('path');
const fs           = require('fs');
const signalEngine = require('./services/signalEngine');
const journalStore = require('./services/journalStore');

// ── Config ────────────────────────────────────────────────────────────────────
const SIGNAL_ONLY_MODE = (process.env.SIGNAL_ONLY_MODE === 'true');
const BOT_TOKEN        = process.env.TELEGRAM_BOT_TOKEN || '';
const CHAT_ID          = process.env.TELEGRAM_CHAT_ID   || '';
const SIGNAL_FILE      = path.resolve(__dirname, '../python/data/latest_signal.json');
const SIGNAL_DIR       = path.dirname(SIGNAL_FILE);

// Trade constants (for Telegram alerts from Node — Python uses its own config)
const LOT_SIZE         = 65;         // Fallback only — Python fetches live
const TRAIL_MTM        = 1100;
const TARGET_PCT       = 0.20;
const SL_PCT           = 0.15;

// ── Timing (IST offsets in ms) ────────────────────────────────────────────────
const IST_OFFSET_MS    = 5.5 * 60 * 60 * 1000;
const SIGNAL_INTERVAL  = 60 * 1000;   // 60 seconds

// Ensure data dir exists
if (!fs.existsSync(SIGNAL_DIR)) {
    fs.mkdirSync(SIGNAL_DIR, { recursive: true });
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function getISTTime() {
    const now = new Date(Date.now() + IST_OFFSET_MS);
    return {
        hhmm: now.toISOString().substr(11, 5),
        full: now.toISOString()
    };
}

function writeSignalJSON(signal) {
    try {
        const payload = {
            ...signal,
            timestamp: Date.now() / 1000   // Unix epoch seconds
        };
        fs.writeFileSync(SIGNAL_FILE, JSON.stringify(payload, null, 2), 'utf8');
        console.log(`[runner] Signal written: ${signal.direction} ${signal.strike} @ ${signal.premium}`);
    } catch (e) {
        console.error('[runner] writeSignalJSON error:', e.message);
    }
}

function clearSignalJSON() {
    try {
        fs.writeFileSync(SIGNAL_FILE, '{}', 'utf8');
    } catch (e) {
        console.error('[runner] clearSignalJSON error:', e.message);
    }
}

// ── Telegram (Node BOT — only when SIGNAL_ONLY_MODE=false) ───────────────────
async function sendTelegram(message) {
    if (SIGNAL_ONLY_MODE) return;   // Wrapped — skips if paper-only mode
    if (!BOT_TOKEN || !CHAT_ID) return;

    const url = `https://api.telegram.org/bot${BOT_TOKEN}/sendMessage`;
    try {
        const { default: fetch } = await import('node-fetch');
        await fetch(url, {
            method:  'POST',
            headers: { 'Content-Type': 'application/json' },
            body:    JSON.stringify({
                chat_id:    CHAT_ID,
                text:       message,
                parse_mode: 'Markdown'
            })
        });
    } catch (e) {
        console.error('[runner] Telegram send error:', e.message);
    }
}

// ── Journal ───────────────────────────────────────────────────────────────────
function saveToJournal(entry) {
    try {
        const records = journalStore.readJournal();
        records.push(entry);
        journalStore.writeJournal(records);
    } catch (e) {
        console.error('[runner] Journal save error:', e.message);
    }
}

// ── Signal Processing ─────────────────────────────────────────────────────────
let lastSignalKey = null;
let tradeCount    = 0;

async function processSignal(signal) {
    if (!signal || !signal.totalScore) return;   // signal.totalScore — not signal.score

    const { hhmm } = getISTTime();

    // No entry after 3:00 PM
    if (hhmm >= '15:00') {
        console.log('[runner] No entry after 15:00. Skipping signal.');
        return;
    }

    // Max 2 trades
    if (tradeCount >= 2) {
        console.log('[runner] Max 2 trades reached. Skipping.');
        return;
    }

    const sigKey = `${signal.strike}${signal.direction}${signal.expiry}`;

    // Write to JSON (always — Python reads this)
    writeSignalJSON(signal);

    // Node Telegram alert (skipped in SIGNAL_ONLY_MODE)
    const alertMsg = (
        `📡 *Ravikiran BOT*\n` +
        `━━━━━━━━━━━━━━━━━━━\n` +
        `Signal: ${signal.direction} ${signal.strike} | ${signal.expiry}\n` +
        `Premium ≈ ₹${signal.premium}\n` +
        `Score: ${signal.totalScore}\n` +
        `Time: ${hhmm} IST`
    );

    await sendTelegram(alertMsg);

    lastSignalKey = sigKey;
    tradeCount   += 1;

    saveToJournal({
        timestamp:  new Date().toISOString(),
        direction:  signal.direction,
        strike:     signal.strike,
        expiry:     signal.expiry,
        premium:    signal.premium,
        totalScore: signal.totalScore
    });
}

// ── Main Loop ─────────────────────────────────────────────────────────────────
async function main() {
    console.log(`[runner] Starting. SIGNAL_ONLY_MODE=${SIGNAL_ONLY_MODE}`);

    // Clear stale signal on startup
    clearSignalJSON();

    // Send startup alert (Node BOT)
    await sendTelegram(
        `🟢 *Ravikiran BOT*\n` +
        `━━━━━━━━━━━━━━━━━━━\n` +
        `Signal engine started.\n` +
        `Mode: ${SIGNAL_ONLY_MODE ? 'SIGNAL_ONLY (Paper BOT active)' : 'FULL'}`
    );

    while (true) {
        const { hhmm } = getISTTime();

        // Stop loop after 15:20
        if (hhmm >= '15:20') {
            console.log('[runner] 15:20 IST reached. Shutting down signal loop.');
            await sendTelegram(`🔴 *Ravikiran BOT*\nSignal loop ended for today.`);
            break;
        }

        try {
            const signal = await signalEngine.getSignal();
            if (signal) {
                await processSignal(signal);
            }
        } catch (e) {
            console.error('[runner] signalEngine error:', e.message);
        }

        await new Promise(resolve => setTimeout(resolve, SIGNAL_INTERVAL));
    }
}

main().catch(err => {
    console.error('[runner] Fatal error:', err);
    process.exit(1);
});
