/**
 * OmniQuant v2.0 Application Bootstrap: Hash Router, Health Telemetry, and View Controllers.
 */

import { initCsvModal } from './csv_parser.js';
import { initOptionsView } from './options.js';
import { initPortfolioView } from './portfolio.js';
import { initScannerView } from './scanner.js';
import { store } from './store.js';

const tabElements = {
    risk: {
        btn: document.getElementById('tab-portfolio'),
        controls: document.getElementById('portfolio-controls'),
        main: document.getElementById('portfolio-main'),
    },
    options: {
        btn: document.getElementById('tab-options'),
        controls: document.getElementById('options-controls'),
        main: document.getElementById('options-main'),
    },
    scanner: {
        btn: document.getElementById('tab-ideas'),
        controls: document.getElementById('ideas-controls'),
        main: document.getElementById('ideas-main'),
    },
};

function applyActiveTab(tabId) {
    for (const [id, els] of Object.entries(tabElements)) {
        const active = id === tabId;
        els.btn?.classList.toggle('active', active);
        els.controls?.classList.toggle('hidden', !active);
        els.main?.classList.toggle('hidden', !active);
    }
}

async function pingTelemetry() {
    const pill = document.getElementById('api-status-pill');
    if (!pill) return;
    const t0 = performance.now();
    try {
        const resp = await fetch('/api/health', { cache: 'no-store' });
        if (!resp.ok) throw new Error('unhealthy');
        const ms = Math.round(performance.now() - t0);
        pill.textContent = `● API ${ms}ms`;
        pill.className = 'telemetry-pill online';
    } catch (_) {
        pill.textContent = '● API Offline';
        pill.className = 'telemetry-pill offline';
    }
}

function bootstrap() {
    const { tab } = store.parseRouteAndParams();
    applyActiveTab(tab);

    tabElements.risk.btn?.addEventListener('click', () => store.navigate('risk'));
    tabElements.options.btn?.addEventListener('click', () => store.navigate('options'));
    tabElements.scanner.btn?.addEventListener('click', () => store.navigate('scanner'));

    window.addEventListener('hashchange', () => {
        const next = store.parseRouteAndParams();
        applyActiveTab(next.tab);
    });

    store.subscribe((state) => applyActiveTab(state.activeTab));

    const csvModalApi = initCsvModal();
    initPortfolioView(csvModalApi);
    initOptionsView();
    initScannerView(csvModalApi);

    pingTelemetry();
    setInterval(pingTelemetry, 60000);
}

bootstrap();
