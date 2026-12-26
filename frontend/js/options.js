/**
 * Options Pricing (BSM / CRR American), IV Solver, Live Option Chain, and Multi-Leg Strategy Builder.
 */

import { renderOptionsPayoffChart, renderStrategyChart } from './charts.js';
import {
    apiRequest,
    clearNode,
    el,
    formatCurrency,
    renderInlineError,
    renderWarningBanner,
    showToast,
} from './utils.js';

export function initOptionsView() {
    const tickerInput = document.getElementById('opt-ticker');
    const currencySelect = document.getElementById('opt-currency-select');
    const strikeInput = document.getElementById('opt-strike');
    const daysInput = document.getElementById('opt-days');
    const volInput = document.getElementById('opt-vol');
    const rateInput = document.getElementById('opt-rate');
    const divInput = document.getElementById('opt-div');
    const styleSelect = document.getElementById('opt-style');
    const runBtn = document.getElementById('run-options-btn');
    const placeholder = document.getElementById('options-placeholder');
    const resultsContainer = document.getElementById('options-results-container');
    const errorBox = document.getElementById('options-error');
    const warningsBox = document.getElementById('options-warnings');

    // Payoff toggles
    const btnCall = document.getElementById('payoff-call-btn');
    const btnPut = document.getElementById('payoff-put-btn');
    const btnCombined = document.getElementById('payoff-combined-btn');
    const btnCurvePnl = document.getElementById('curve-pnl-btn');
    const btnCurveVal = document.getElementById('curve-value-btn');

    // IV solver controls
    const ivMarketPriceInput = document.getElementById('iv-market-price');
    const ivOptionTypeSelect = document.getElementById('iv-option-type');
    const ivSolveBtn = document.getElementById('btn-solve-iv');
    const ivResultEl = document.getElementById('iv-solver-result');

    // Live option chain controls
    const loadChainBtn = document.getElementById('btn-load-chain');
    const chainExpirySelect = document.getElementById('chain-expiry-select');
    const chainTableWrap = document.getElementById('chain-table-wrap');

    // Strategy builder controls
    const strategyPresetSelect = document.getElementById('strategy-preset');
    const runStrategyBtn = document.getElementById('btn-run-strategy');
    const strategySummaryEl = document.getElementById('strategy-summary');
    const strategyLegsWrap = document.getElementById('strategy-legs-wrap');

    let currentPayoffData = null;
    let currentViewMode = 'combined';
    let currentCurveType = 'pnl';
    let resolvedCurrency = 'INR';

    function updatePayoffButtons() {
        const map = [
            [btnCall, currentViewMode === 'call'],
            [btnPut, currentViewMode === 'put'],
            [btnCombined, currentViewMode === 'combined'],
        ];
        for (const [b, active] of map) {
            if (!b) continue;
            b.className = active ? 'seg-btn active' : 'seg-btn';
        }
        if (btnCurvePnl) btnCurvePnl.className = currentCurveType === 'pnl' ? 'seg-btn active' : 'seg-btn';
        if (btnCurveVal) btnCurveVal.className = currentCurveType === 'value' ? 'seg-btn active' : 'seg-btn';
    }

    function redrawChart() {
        if (!currentPayoffData) return;
        renderOptionsPayoffChart('optionsChart', currentPayoffData, currentViewMode, currentCurveType, resolvedCurrency);
    }

    btnCall?.addEventListener('click', () => { currentViewMode = 'call'; updatePayoffButtons(); redrawChart(); });
    btnPut?.addEventListener('click', () => { currentViewMode = 'put'; updatePayoffButtons(); redrawChart(); });
    btnCombined?.addEventListener('click', () => { currentViewMode = 'combined'; updatePayoffButtons(); redrawChart(); });
    btnCurvePnl?.addEventListener('click', () => { currentCurveType = 'pnl'; updatePayoffButtons(); redrawChart(); });
    btnCurveVal?.addEventListener('click', () => { currentCurveType = 'value'; updatePayoffButtons(); redrawChart(); });

    function populateGreekGrid(prefix, greeks) {
        for (const name of ['delta', 'gamma', 'theta', 'vega', 'rho', 'vanna', 'vomma', 'charm']) {
            const node = document.getElementById(`${prefix}-${name}`);
            if (node && greeks[name] !== undefined) {
                node.textContent = Number(greeks[name]).toFixed(4);
            }
        }
    }

    function buildPayloadBase() {
        const ticker = tickerInput.value.trim().toUpperCase();
        const strike = parseFloat(strikeInput.value);
        const days = parseInt(daysInput.value, 10);
        const volRaw = volInput.value.trim();
        const rateRaw = rateInput?.value.trim();
        const divRaw = divInput?.value.trim();

        const payload = {
            ticker,
            strike_price: strike,
            days_to_expiry: days,
            option_style: styleSelect?.value || 'auto',
            dividend_yield: divRaw ? parseFloat(divRaw) / 100.0 : 0.0,
        };
        if (volRaw) payload.volatility_override = parseFloat(volRaw) / 100.0;
        if (rateRaw) payload.risk_free_rate = parseFloat(rateRaw) / 100.0;
        return payload;
    }

    runBtn.addEventListener('click', async () => {
        renderInlineError(errorBox, '');
        const payload = buildPayloadBase();
        if (!payload.ticker || !Number.isFinite(payload.strike_price) || payload.strike_price <= 0 || !Number.isFinite(payload.days_to_expiry)) {
            renderInlineError(errorBox, 'Please enter a valid ticker, positive strike price, and days to expiry.');
            return;
        }

        runBtn.disabled = true;
        runBtn.textContent = 'Calculating...';

        try {
            const data = await apiRequest('options-calc', '/api/options', {
                method: 'POST',
                body: JSON.stringify(payload),
            });

            // Auto-sync currency display with the asset's REAL exchange currency!
            resolvedCurrency = data.currency || 'USD';
            currencySelect.value = resolvedCurrency;

            document.getElementById('opt-current-price').textContent = formatCurrency(data.current_price, resolvedCurrency);
            document.getElementById('opt-current-vol').textContent = `${(data.calculated_volatility * 100).toFixed(2)}% (${data.volatility_source === 'override' ? 'IV' : 'Hist'})`;
            document.getElementById('opt-meta-style').textContent = `${data.option_style.toUpperCase()}  ·  r=${(data.risk_free_rate_used * 100).toFixed(2)}%  ·  q=${(data.dividend_yield_used * 100).toFixed(2)}%  ·  ${data.data_timestamp}`;

            document.getElementById('call-price-display').textContent = formatCurrency(data.call_price, resolvedCurrency);
            document.getElementById('put-price-display').textContent = formatCurrency(data.put_price, resolvedCurrency);
            document.getElementById('call-ee-sub').textContent = data.early_exercise_premium.call > 0.005
                ? `Early Exercise Prem: ${formatCurrency(data.early_exercise_premium.call, resolvedCurrency)}`
                : `BE: ${formatCurrency(data.breakevens_and_pop.call_breakeven, resolvedCurrency)} · PoP: ${data.breakevens_and_pop.call_pop_pct.toFixed(1)}%`;
            document.getElementById('put-ee-sub').textContent = data.early_exercise_premium.put > 0.005
                ? `Early Exercise Prem: ${formatCurrency(data.early_exercise_premium.put, resolvedCurrency)}`
                : `BE: ${formatCurrency(data.breakevens_and_pop.put_breakeven, resolvedCurrency)} · PoP: ${data.breakevens_and_pop.put_pop_pct.toFixed(1)}%`;

            populateGreekGrid('call', data.greeks.call);
            populateGreekGrid('put', data.greeks.put);

            currentPayoffData = data.payoff_data;
            updatePayoffButtons();
            redrawChart();
            renderWarningBanner(warningsBox, data.warnings || []);

            placeholder.classList.add('hidden');
            resultsContainer.classList.remove('hidden');
        } catch (err) {
            if (err.isAbort) return;
            renderInlineError(errorBox, err.message);
            showToast(err.message, 'error');
        } finally {
            runBtn.disabled = false;
            runBtn.textContent = 'Calculate Price'; // Consistent label (fixes drift bug)
        }
    });

    ivSolveBtn?.addEventListener('click', async () => {
        const marketPrice = parseFloat(ivMarketPriceInput?.value || '');
        if (!Number.isFinite(marketPrice) || marketPrice <= 0) {
            showToast('Enter a positive observed option market price to solve IV.', 'error');
            return;
        }
        const base = buildPayloadBase();
        ivSolveBtn.disabled = true;
        if (ivResultEl) ivResultEl.textContent = 'Solving...';
        try {
            const resp = await apiRequest('options-iv', '/api/options/iv', {
                method: 'POST',
                body: JSON.stringify({
                    ticker: base.ticker,
                    strike_price: base.strike_price,
                    days_to_expiry: Math.max(1, base.days_to_expiry),
                    market_price: marketPrice,
                    option_type: ivOptionTypeSelect?.value || 'call',
                    risk_free_rate: base.risk_free_rate,
                    dividend_yield: base.dividend_yield,
                    option_style: base.option_style,
                }),
            });
            const pct = resp.implied_volatility_pct.toFixed(2);
            if (ivResultEl) ivResultEl.textContent = `Solved IV: ${pct}% (${resp.option_style})`;
            volInput.value = pct;
            showToast(`Implied volatility solved: ${pct}% (applied to calculator).`, 'success');
        } catch (err) {
            if (err.isAbort) return;
            if (ivResultEl) ivResultEl.textContent = err.message;
            showToast(err.message, 'error');
        } finally {
            ivSolveBtn.disabled = false;
        }
    });

    async function loadOptionChain(expiry = null) {
        const ticker = tickerInput.value.trim().toUpperCase();
        if (!ticker) return;
        loadChainBtn.disabled = true;
        clearNode(chainTableWrap);
        chainTableWrap.appendChild(el('p', { className: 'muted', text: 'Fetching live option chain...' }));
        try {
            const q = expiry ? `?expiry=${encodeURIComponent(expiry)}` : '';
            const chain = await apiRequest('opt-chain', `/api/options/chain/${encodeURIComponent(ticker)}${q}`);
            resolvedCurrency = chain.currency || resolvedCurrency;
            currencySelect.value = resolvedCurrency;

            clearNode(chainExpirySelect);
            for (const exp of chain.expiries || []) {
                const opt = el('option', { value: exp, text: exp });
                if (exp === chain.selected_expiry) opt.selected = true;
                chainExpirySelect.appendChild(opt);
            }
            chainExpirySelect.classList.remove('hidden');

            clearNode(chainTableWrap);
            const table = el('table', { className: 'data-table' });
            table.appendChild(el('thead', {}, [
                el('tr', {}, [
                    el('th', { text: 'Strike' }),
                    el('th', { text: 'Last' }),
                    el('th', { text: 'Bid / Ask' }),
                    el('th', { text: 'Market IV' }),
                    el('th', { text: 'OI' }),
                    el('th', { text: '' }),
                ]),
            ]));
            const tbody = el('tbody');
            for (const row of (chain.calls || []).slice(0, 12)) {
                const ivPct = row.impliedVolatility != null ? `${(row.impliedVolatility * 100).toFixed(1)}%` : '—';
                tbody.appendChild(el('tr', {}, [
                    el('td', { className: 'mono', text: formatCurrency(row.strike, resolvedCurrency, 2) }),
                    el('td', { className: 'mono', text: row.lastPrice != null ? formatCurrency(row.lastPrice, resolvedCurrency, 2) : '—' }),
                    el('td', { className: 'mono', text: `${row.bid ?? '—'} / ${row.ask ?? '—'}` }),
                    el('td', { className: 'mono', text: ivPct }),
                    el('td', { className: 'mono', text: row.openInterest ?? '—' }),
                    el('td', {}, [
                        el('button', {
                            type: 'button',
                            className: 'secondary-btn btn-xs',
                            text: 'Use',
                            onclick: () => {
                                strikeInput.value = String(row.strike);
                                if (row.impliedVolatility != null) {
                                    volInput.value = (row.impliedVolatility * 100).toFixed(2);
                                }
                                if (chain.selected_expiry) {
                                    const diffDays = Math.max(1, Math.round((new Date(chain.selected_expiry) - new Date()) / 86400000));
                                    daysInput.value = String(diffDays);
                                }
                                showToast(`Loaded strike ${row.strike} into pricer.`, 'info');
                            },
                        }),
                    ]),
                ]));
            }
            table.appendChild(tbody);
            chainTableWrap.appendChild(table);
        } catch (err) {
            if (err.isAbort) return;
            clearNode(chainTableWrap);
            chainTableWrap.appendChild(el('p', { className: 'muted', text: err.message }));
        } finally {
            loadChainBtn.disabled = false;
        }
    }

    loadChainBtn?.addEventListener('click', () => loadOptionChain(null));
    chainExpirySelect?.addEventListener('change', (e) => loadOptionChain(e.target.value));

    runStrategyBtn?.addEventListener('click', async () => {
        const base = buildPayloadBase();
        if (!base.ticker) return;
        runStrategyBtn.disabled = true;
        try {
            const strat = await apiRequest('opt-strategy', '/api/options/strategy', {
                method: 'POST',
                body: JSON.stringify({
                    ticker: base.ticker,
                    days_to_expiry: base.days_to_expiry,
                    preset: strategyPresetSelect?.value || 'iron_condor',
                    volatility_override: base.volatility_override,
                    risk_free_rate: base.risk_free_rate,
                    dividend_yield: base.dividend_yield,
                }),
            });
            resolvedCurrency = strat.currency || resolvedCurrency;
            renderStrategyChart('strategyChart', strat, resolvedCurrency);

            clearNode(strategySummaryEl);
            const costLabel = strat.net_debit >= 0 ? 'Net Debit' : 'Net Credit';
            const maxProfitTxt = strat.unlimited_profit ? 'Unlimited' : formatCurrency(strat.max_profit, resolvedCurrency);
            const maxLossTxt = strat.unlimited_loss ? 'Unlimited' : formatCurrency(strat.max_loss, resolvedCurrency);
            const besTxt = (strat.breakevens || []).map(b => formatCurrency(b, resolvedCurrency)).join(', ') || 'None';

            strategySummaryEl.appendChild(el('div', { className: 'mini-kpi-grid' }, [
                el('div', { className: 'mini-kpi' }, [
                    el('span', { className: 'mini-label', text: costLabel }),
                    el('strong', { className: 'mono', text: formatCurrency(Math.abs(strat.net_debit), resolvedCurrency) }),
                ]),
                el('div', { className: 'mini-kpi' }, [
                    el('span', { className: 'mini-label', text: 'Max Profit' }),
                    el('strong', { className: 'mono text-success', text: maxProfitTxt }),
                ]),
                el('div', { className: 'mini-kpi' }, [
                    el('span', { className: 'mini-label', text: 'Max Loss' }),
                    el('strong', { className: 'mono text-danger', text: maxLossTxt }),
                ]),
                el('div', { className: 'mini-kpi' }, [
                    el('span', { className: 'mini-label', text: 'Breakeven(s)' }),
                    el('strong', { className: 'mono', text: besTxt }),
                ]),
            ]));

            clearNode(strategyLegsWrap);
            const list = el('div', { className: 'leg-pills' });
            for (const leg of strat.legs || []) {
                const sideClass = leg.side === 'long' ? 'badge-success' : 'badge-danger';
                list.appendChild(el('span', {
                    className: `badge ${sideClass}`,
                    text: `${leg.side.toUpperCase()} ${leg.qty}× ${leg.option_type.toUpperCase()} @ ${formatCurrency(leg.strike, resolvedCurrency, 2)} (${formatCurrency(leg.unit_price, resolvedCurrency, 2)})`,
                }));
            }
            strategyLegsWrap.appendChild(list);
            resultsContainer.classList.remove('hidden');
            placeholder.classList.add('hidden');
        } catch (err) {
            if (err.isAbort) return;
            showToast(err.message, 'error');
        } finally {
            runStrategyBtn.disabled = false;
        }
    });
}
