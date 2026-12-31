/**
 * Technical Market Screener & AI Narration view controller.
 * Uses safe DOM creation exclusively (ZERO innerHTML XSS).
 */

import { setupCsvDropZone } from './csv_parser.js';
import { store } from './store.js';
import {
    apiRequest,
    clearNode,
    el,
    formatCurrency,
    renderInlineError,
    showToast,
} from './utils.js';

function regimeBadgeClass(label = '') {
    const l = label.toLowerCase();
    if (l.includes('bullish') || l.includes('constructive')) return 'badge-success';
    if (l.includes('bearish') || l.includes('cautious')) return 'badge-danger';
    return 'badge-warn';
}

function buildFactorBar(name, value, maxAbs) {
    const pct = Math.min(100, Math.round((Math.abs(value) / maxAbs) * 100));
    const cls = value >= 0 ? 'bar-pos' : 'bar-neg';
    return el('div', { className: 'factor-row' }, [
        el('span', { className: 'factor-label', text: name }),
        el('div', { className: 'factor-track' }, [
            el('div', { className: `factor-fill ${cls}`, style: { width: `${pct}%` } }),
        ]),
        el('span', { className: 'factor-val mono', text: `${value >= 0 ? '+' : ''}${Number(value).toFixed(0)}` }),
    ]);
}

export function initScannerView(csvModalApi) {
    const tickersInput = document.getElementById('ideas-tickers');
    const usePortfolioBtn = document.getElementById('btn-use-portfolio-tickers');
    const preferNseCheck = document.getElementById('ideas-prefer-nse');
    const runBtn = document.getElementById('run-ideas-btn');
    const aiBtn = document.getElementById('btn-generate-ai-ideas');
    const loadingDiv = document.getElementById('ideas-loading');
    const placeholder = document.getElementById('ideas-placeholder');
    const resultsContainer = document.getElementById('ideas-results-container');
    const errorBox = document.getElementById('ideas-error');

    let lastMarketData = null;
    let lastTickers = [];

    usePortfolioBtn?.addEventListener('click', () => {
        const list = store.getState().tickers;
        if (list.length > 0) {
            tickersInput.value = list.join(', ');
            showToast(`Loaded ${list.length} holding(s) from Portfolio Risk.`, 'info');
        }
    });

    setupCsvDropZone('ideas-drop-zone', 'ideas-csv-input', 'ideas-csv-status', csvModalApi, (result) => {
        if (result.items.length > 0) {
            const unique = [...new Set(result.items.map(i => i.ticker))];
            tickersInput.value = unique.join(', ');
            if (result.isIndian && preferNseCheck) preferNseCheck.checked = true;
        }
    });

    function renderCards(tickers, marketData, analysis, disclaimer) {
        clearNode(resultsContainer);

        if (disclaimer) {
            resultsContainer.appendChild(el('div', { className: 'disclaimer-banner' }, [
                el('strong', { text: 'Non-Advisory Notice: ' }),
                document.createTextNode(disclaimer),
            ]));
        }

        const providerTxt = analysis?.provider_used
            ? `Commentary Source: ${analysis.provider_used}${analysis.model_used ? ` (${analysis.model_used})` : ''}`
            : '';
        if (providerTxt) {
            resultsContainer.appendChild(el('div', { className: 'meta-strip mono', text: providerTxt }));
        }

        for (const ticker of tickers) {
            const stats = marketData[ticker];
            const ai = analysis?.[ticker];
            if (!stats) continue;

            const ccy = stats.currency || 'USD';
            const sc = stats.scorecard || { composite_score: 0, regime_label: 'Neutral / Range-Bound', factors: {} };
            const factors = sc.factors || {};

            const headerLeft = el('div', { className: 'scanner-title-group' }, [
                el('h3', { className: 'mono', text: ticker }),
                stats.active_ticker && stats.active_ticker !== ticker
                    ? el('span', { className: 'badge badge-muted', text: `→ ${stats.active_ticker}` })
                    : null,
                el('span', { className: `badge ${regimeBadgeClass(ai?.regime_label || sc.regime_label)}`, text: ai?.regime_label || sc.regime_label }),
                el('span', { className: 'badge badge-muted mono', text: `Score ${sc.composite_score >= 0 ? '+' : ''}${sc.composite_score.toFixed(1)}` }),
            ]);

            const headerRight = el('div', { className: 'scanner-price-group mono' }, [
                el('strong', { text: formatCurrency(stats.current_price, ccy) }),
                el('span', {
                    className: 'muted',
                    text: `1M: ${(stats['1_month_return'] * 100).toFixed(1)}%  ·  Vol: ${(stats.volatility * 100).toFixed(1)}%`,
                }),
            ]);

            const metricGrid = el('div', { className: 'indicator-grid mono' }, [
                el('div', { className: 'ind-pill' }, [el('span', { text: 'Wilder RSI(14)' }), el('strong', { text: stats.rsi_14.toFixed(1) })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'MACD / Sig' }), el('strong', { text: `${stats.macd.toFixed(2)} / ${stats.macd_signal.toFixed(2)}` })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'ADX(14)' }), el('strong', { text: stats.adx_14.toFixed(1) })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'ATR(14)' }), el('strong', { text: `${stats.atr_pct.toFixed(2)}%` })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'BB %B' }), el('strong', { text: stats.bb_pct_b.toFixed(2) })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'HV %ile' }), el('strong', { text: `${stats.hv_percentile.toFixed(0)}th` })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'Vol Z-Score' }), el('strong', { text: `${stats.volume_zscore >= 0 ? '+' : ''}${stats.volume_zscore.toFixed(2)}` })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: 'Beta' }), el('strong', { text: stats.beta != null ? stats.beta.toFixed(2) : 'N/A' })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: '52W High Dist' }), el('strong', { text: `${stats.dist_52w_high_pct.toFixed(1)}%` })]),
                el('div', { className: 'ind-pill' }, [el('span', { text: '52W Low Dist' }), el('strong', { text: `+${stats.dist_52w_low_pct.toFixed(1)}%` })]),
            ]);

            const card = el('article', { className: 'card glass-panel scanner-card' }, [
                el('div', { className: 'scanner-card-header' }, [headerLeft, headerRight]),
                stats.earnings_warning
                    ? el('div', { className: 'earnings-badge', text: `⚠ ${stats.earnings_warning}` })
                    : null,
                stats.warnings?.length
                    ? el('div', { className: 'inline-note', text: stats.warnings.join(' · ') })
                    : null,
                metricGrid,
                el('div', { className: 'scanner-body-grid' }, [
                    el('div', { className: 'scanner-subpanel' }, [
                        el('h4', { text: 'Multi-Factor Breakdown' }),
                        buildFactorBar('Trend', factors.trend || 0, 30),
                        buildFactorBar('Momentum', factors.momentum || 0, 30),
                        buildFactorBar('Mean Rev.', factors.mean_reversion || 0, 25),
                        buildFactorBar('Confirm.', factors.confirmation || 0, 15),
                    ]),
                    el('div', { className: 'scanner-subpanel' }, [
                        el('h4', { text: 'Technical Regime Summary' }),
                        el('p', { className: 'muted', text: ai?.technical_summary || 'Run AI Commentary for narrative context.' }),
                    ]),
                    el('div', { className: 'scanner-subpanel accent-subpanel' }, [
                        el('h4', { text: 'Options Mechanics (Study)' }),
                        el('div', { className: 'opt-mech-title', text: ai?.options_mechanic || '—' }),
                        el('p', { className: 'muted', text: ai?.options_rationale || '' }),
                    ]),
                ]),
            ]);
            resultsContainer.appendChild(card);
        }
    }

    runBtn.addEventListener('click', async () => {
        renderInlineError(errorBox, '');
        const tickers = [...new Set(tickersInput.value.split(',').map(t => t.trim().toUpperCase()).filter(Boolean))];
        if (tickers.length === 0) {
            renderInlineError(errorBox, 'Please enter at least one valid ticker.');
            return;
        }
        if (tickers.length > 25) {
            renderInlineError(errorBox, 'Maximum 25 tickers supported per scan.');
            return;
        }

        placeholder.classList.add('hidden');
        resultsContainer.classList.add('hidden');
        loadingDiv.classList.remove('hidden');
        runBtn.disabled = true;
        runBtn.textContent = 'Scanning...';
        if (aiBtn) aiBtn.classList.add('hidden');

        try {
            const data = await apiRequest('scanner-run', '/api/trade_ideas', {
                method: 'POST',
                body: JSON.stringify({
                    tickers,
                    prefer_nse: Boolean(preferNseCheck?.checked),
                    include_ai: false,
                }),
            });
            lastMarketData = data.market_data;
            lastTickers = tickers;
            renderCards(tickers, data.market_data, data.ai_analysis, data.disclaimer);
            resultsContainer.classList.remove('hidden');
            if (aiBtn) aiBtn.classList.remove('hidden');
        } catch (err) {
            if (err.isAbort) return;
            renderInlineError(errorBox, err.message);
            showToast(err.message, 'error');
            placeholder.classList.remove('hidden');
        } finally {
            loadingDiv.classList.add('hidden');
            runBtn.disabled = false;
            runBtn.textContent = 'Scan Technicals';
        }
    });

    aiBtn?.addEventListener('click', async () => {
        if (!lastMarketData || lastTickers.length === 0) return;
        aiBtn.disabled = true;
        aiBtn.textContent = 'Narrating...';
        try {
            const resp = await apiRequest('scanner-ai', '/api/trade_ideas/narrate', {
                method: 'POST',
                body: JSON.stringify({ tickers: lastTickers, market_data: lastMarketData }),
            }, 22000);
            renderCards(lastTickers, lastMarketData, resp.ai_analysis, resp.disclaimer);
            const provider = resp.ai_analysis.provider_used;
            if (provider === 'algorithmic') {
                showToast('AI providers timed out or were unavailable; showing algorithmic summary.', 'info');
            } else {
                showToast(`AI narration loaded via ${provider}.`, 'success');
            }
        } catch (err) {
            if (err.isAbort) return;
            showToast(err.message, 'error');
        } finally {
            aiBtn.disabled = false;
            aiBtn.textContent = 'Generate AI Commentary';
        }
    });
}
