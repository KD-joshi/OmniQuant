/**
 * Shared reactive application state with localStorage persistence and URL hash deep linking.
 */

const STORAGE_KEY = 'omniquant_state_v2';

const DEFAULT_STATE = {
    activeTab: 'risk',
    currency: 'INR',
    tickers: ['RELIANCE.NS', 'TCS.NS'],
    tickerAmounts: null, // { "RELIANCE.NS": 50000, ... } or null for equal weights
    lastSimulation: null,
    lastScan: null,
};

const VALID_TABS = new Set(['risk', 'options', 'scanner']);

class AppStore {
    constructor() {
        this._listeners = new Set();
        this._state = this._load();
    }

    _load() {
        try {
            const raw = localStorage.getItem(STORAGE_KEY);
            if (!raw) return { ...DEFAULT_STATE };
            const parsed = JSON.parse(raw);
            return {
                ...DEFAULT_STATE,
                currency: parsed.currency === 'USD' ? 'USD' : 'INR',
                tickers: Array.isArray(parsed.tickers) && parsed.tickers.length > 0
                    ? parsed.tickers.slice(0, 25)
                    : DEFAULT_STATE.tickers,
                tickerAmounts: parsed.tickerAmounts && typeof parsed.tickerAmounts === 'object'
                    ? parsed.tickerAmounts
                    : null,
            };
        } catch (_) {
            return { ...DEFAULT_STATE };
        }
    }

    _persist() {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify({
                currency: this._state.currency,
                tickers: this._state.tickers,
                tickerAmounts: this._state.tickerAmounts,
            }));
        } catch (_) {
            // Storage quota or private mode; ignore silently.
        }
    }

    getState() {
        return { ...this._state };
    }

    setState(patch) {
        this._state = { ...this._state, ...patch };
        this._persist();
        for (const fn of this._listeners) {
            try { fn(this._state); } catch (_) { /* listener error isolated */ }
        }
    }

    subscribe(fn) {
        this._listeners.add(fn);
        return () => this._listeners.delete(fn);
    }

    parseRouteAndParams() {
        const hash = (window.location.hash || '#/risk').replace(/^#\/?/, '');
        const [pathPart, queryPart] = hash.split('?');
        const tab = VALID_TABS.has(pathPart) ? pathPart : 'risk';
        const params = new URLSearchParams(queryPart || '');
        const tickersParam = params.get('tickers');
        const ccyParam = params.get('currency');

        const patch = { activeTab: tab };
        if (tickersParam) {
            const parsed = tickersParam.split(',').map(t => t.trim().toUpperCase()).filter(Boolean).slice(0, 25);
            if (parsed.length > 0) patch.tickers = parsed;
        }
        if (ccyParam === 'USD' || ccyParam === 'INR') {
            patch.currency = ccyParam;
        }
        this.setState(patch);
        return { tab, params };
    }

    navigate(tab) {
        const target = VALID_TABS.has(tab) ? tab : 'risk';
        const targetHash = `#/${target}`;
        if (window.location.hash !== targetHash && !window.location.hash.startsWith(`${targetHash}?`)) {
            window.location.hash = targetHash;
        }
        this.setState({ activeTab: target });
    }

    buildShareUrl(tab, extraParams = {}) {
        const params = new URLSearchParams();
        if (this._state.tickers && this._state.tickers.length > 0) {
            params.set('tickers', this._state.tickers.join(','));
        }
        params.set('currency', this._state.currency);
        for (const [k, v] of Object.entries(extraParams)) {
            if (v !== undefined && v !== null && v !== '') params.set(k, String(v));
        }
        return `${window.location.origin}${window.location.pathname}#/${tab}?${params.toString()}`;
    }
}

export const store = new AppStore();
