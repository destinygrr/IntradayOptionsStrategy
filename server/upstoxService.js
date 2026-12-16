/**
 * Upstox Data Service
 * Replaces nseService.js with Upstox API.
 *
 * API Version mix (confirmed from Upstox docs):
 * - Option Chain      : v2  (no v3 exists yet)
 * - Option Contracts  : v2  (expiry dates)
 * - Spot Price (LTP)  : v3
 * - India VIX         : v3/market-quote/quotes
 */

const https = require('https');

const BASE_URL = 'api.upstox.com';
const TTL_MS   = 60_000;   // 60 s — matches our run cadence
const TIMEOUT  = 15_000;   // 15 s request timeout

// ─── in-memory cache ──────────────────────────────────────────────────────────
class MemoryCache {
  constructor (ttl = TTL_MS) { this.ttl = ttl; this.store = new Map(); }
  get (key) {
    const e = this.store.get(key);
    if (!e) return null;
    if (Date.now() - e.ts > this.ttl) { this.store.delete(key); return null; }
    return e.data;
  }
  set (key, data) { this.store.set(key, { data, ts: Date.now() }); }
}

// ─── raw HTTPS helper ─────────────────────────────────────────────────────────
function apiGet (path) {
  return new Promise((resolve, reject) => {
    const token = process.env.UPSTOX_ACCESS_TOKEN;
    if (!token) return reject(new Error('UPSTOX_ACCESS_TOKEN env var is not set'));

    const options = {
      hostname : BASE_URL,
      path,
      method   : 'GET',
      headers  : {
        Authorization : `Bearer ${token}`,
        Accept        : 'application/json',
      },
    };

    const req = https.request(options, res => {
      let raw = '';
      res.on('data', c => (raw += c));
      res.on('end', () => {
        try {
          const json = JSON.parse(raw);
          if (json.status === 'success') return resolve(json.data);
          reject(new Error(
            `Upstox API error: ${json.errors?.[0]?.message || json.message || raw}`
          ));
        } catch (e) {
          reject(new Error(`JSON parse failed: ${e.message}`));
        }
      });
    });

    req.setTimeout(TIMEOUT, () => {
      req.destroy();
      reject(new Error(`Request timed out: ${path}`));
    });
    req.on('error', reject);
    req.end();
  });
}

// ─── get nearest weekly expiry (v2 endpoint) ─────────────────────────────────
async function getNearestExpiry () {
  try {
    const data = await apiGet(
      '/v2/option/contract?instrument_key=NSE_INDEX%7CNifty%2050'
    );
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const expiries = [...new Set((data || []).map(d => d.expiry))]
      .filter(e => new Date(e) >= today)
      .sort();
    if (expiries.length) return expiries[0];
  } catch (err) {
    console.error('getNearestExpiry failed — using calculated Thursday:', err.message);
  }
  // fallback: nearest Thursday
  const d    = new Date();
  const diff = (4 - d.getDay() + 7) % 7 || 7;
  d.setDate(d.getDate() + diff);
  return d.toISOString().split('T')[0];
}

// ─── transform Upstox chain → shape signalEngine.js expects ──────────────────
function toNSEShape (upstoxRows, spot, expiry) {
  const rows = (upstoxRows || [])
    .map(item => {
      const row = {
        strikePrice : item.strike_price,
        expiryDate  : item.expiry,
      };

      const mapLeg = leg => {
        if (!leg?.market_data) return undefined;
        const md  = leg.market_data;
        const oi  = md.oi      || 0;
        const poi = md.prev_oi || oi;
        return {
          openInterest         : oi,
          changeinOpenInterest : oi - poi,
          totalTradedVolume    : md.volume || 0,
          impliedVolatility    : leg.option_greeks?.iv || 0,
          lastPrice            : md.ltp    || 0,
        };
      };

      const ce = mapLeg(item.call_options);
      const pe = mapLeg(item.put_options);
      if (ce) row.CE = ce;
      if (pe) row.PE = pe;
      return row;
    })
    .sort((a, b) => a.strikePrice - b.strikePrice);

  return {
    records  : {
      underlyingValue : spot,
      timestamp       : new Date().toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }),
      expiryDates     : [expiry],
    },
    filtered : { data: rows },
  };
}

// ─── main service ─────────────────────────────────────────────────────────────
class UpstoxService {
  constructor () { this.cache = new MemoryCache(); }

  /**
   * Nifty 50 live spot price
   * Uses v3/market-quote/ltp
   */
  async getSpotPrice () {
    const hit = this.cache.get('spot');
    if (hit) return hit;
    try {
      const data = await apiGet(
        '/v3/market-quote/ltp?instrument_key=NSE_INDEX%7CNifty%2050'
      );
      const spot = data?.['NSE_INDEX|Nifty 50']?.last_price || 0;
      this.cache.set('spot', spot);
      return spot;
    } catch (err) {
      console.error('getSpotPrice failed:', err.message);
      return 0;
    }
  }

  /**
   * Drop-in replacement for nseService.getOptionChain()
   * Uses v2/option/chain (no v3 exists for option chain)
   * Returns exact shape signalEngine.js expects
   */
  async getOptionChain (symbol = 'NIFTY') {
    const key = `oc_${symbol}`;
    const hit = this.cache.get(key);
    if (hit) return hit;

    const [spot, expiry] = await Promise.all([
      this.getSpotPrice(),
      getNearestExpiry(),
    ]);

    console.log(`📡 Upstox option chain | ${symbol} | expiry: ${expiry} | spot: ${spot}`);

    const raw  = await apiGet(
      `/v2/option/chain?instrument_key=NSE_INDEX%7CNifty%2050&expiry_date=${expiry}`
    );
    const data = toNSEShape(raw, spot, expiry);
    this.cache.set(key, data);
    return data;
  }

  /**
   * India VIX
   * Uses v3/market-quote/quotes
   * Returns { last, percentChange } — same shape analyzeVIX() expects
   */
  async getVIX () {
    const hit = this.cache.get('vix');
    if (hit) return hit;
    try {
      const data = await apiGet(
        '/v3/market-quote/quotes?instrument_key=NSE_INDEX%7CIndia%20VIX'
      );
      const v = data?.['NSE_INDEX|India VIX'];
      if (!v) return null;
      const vix = {
        last          : v.last_price || 0,
        percentChange : v.ohlc?.close
          ? ((v.last_price - v.ohlc.close) / v.ohlc.close) * 100
          : 0,
      };
      this.cache.set('vix', vix);
      return vix;
    } catch (err) {
      console.error('getVIX failed:', err.message);
      return null;
    }
  }
}

module.exports = new UpstoxService();
