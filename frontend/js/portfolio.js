/**
 * Portfolio Risk (Monte Carlo VaR / CVaR) view controller.
 */

import { renderCorrelationHeatmap, renderHistogramChart, renderSimulationChart } from './charts.js';
import { setupCsvDropZone } from './csv_parser.js';
import { store } from './store.js';
import {
    apiRequest,
    clearNode,
    downloadBlob,
    el,
    formatCurrency,
    renderInlineError,
    renderWarningBanner,
    showToast,
} from './utils.js';

export function initPortfolioView(csvModalApi) {
    const presetSelect = document.getElementById('portfolio-preset');
    const customTickersGroup = document.getElementById('custom-tickers-group');
    const tickersInput = document.getElementById('tickers');
    const quickIndianBtn = document.getElementById('btn-preset-indian');
    const quickCryptoBtn = document.getElementById('btn-preset-crypto');
    const investmentInput = document.getElementById('investment');
    const currencySelect = document.getElementById('currency-select');
    const durationVal = document.getElementById('duration-val');
    const durationUnit = document.getElementById('duration-unit');
    const durationWarning = document.getElementById('duration-warning');
    const varSlider = document.getElementById('var-slider');
    const varValueDisplay = document.getElementById('var-value-display');
    const modelSelect = document.getElementById('sim-model');
    const driftSelect = document.getElementById('sim-drift');
    const rebalanceSelect = document.getElementById('sim-rebalance');
    const simsCountSelect = document.getElementById('sim-count');
    const seedInput = document.getElementById('sim-seed');
    const preferNseCheck = document.getElementById('sim-prefer-nse');

    const btnCustomizeDist = document.getElementById('btn-customize-dist');
    const customAmountsContainer = document.getElementById('custom-amounts-container');
    const btnCancelCustomDist = document.getElementById('btn-cancel-custom-dist');
    const runBtn = document.getElementById('run-btn');
    const loadingDiv = document.getElementById('loading');
    const placeholder = document.getElementById('placeholder');
    const resultsContainer = document.getElementById('results-container');
    const errorBox = document.getElementById('portfolio-error');
    const warningsBox = document.getElementById('portfolio-warnings');
    const advisorText = document.getElementById('advisor-text');
    const advisorMeta = document.getElementById('advisor-meta');
    const exportCsvBtn = document.getElementById('btn-export-sim-csv');
    const shareBtn = document.getElementById('btn-share-sim');

    let isCustomDistribution = false;
    let lastResult = null;

    // Hydrate from shared store
    const initial = store.getState();
    currencySelect.value = initial.currency;
    tickersInput.value = initial.tickers.join(', ');

    function recalculateTotalInvestment() {
        const inputs = customAmountsContainer.querySelectorAll('.custom-dist-amount');
        let total = 0;
        inputs.forEach(inp => {
            const v = parseFloat(inp.value);
            if (Number.isFinite(v) && v > 0) total += v;
        });
        investmentInput.value = Math.round(total * 100) / 100;
    }

    function createTickerRow(tickerName, amount) {
        const tickerInput = el('input', {
            type: 'text',
            value: tickerName,
            className: 'custom-dist-ticker',
            placeholder: 'Ticker',
            style: { flex: '1.2' },
        });
        const amountInput = el('input', {
            type: 'number',
            value: amount,
            className: 'custom-dist-amount',
            min: '0',
            step: 'any',
            placeholder: 'Amount',
            style: { flex: '1' },
            oninput: recalculateTotalInvestment,
        });
        const row = el('div', { className: 'custom-dist-row' });
        const removeBtn = el('button', {
            type: 'button',
            text: '×',
            className: 'secondary-btn btn-remove-row',
            'aria-label': `Remove ${tickerName || 'row'}`,
            onclick: () => {
                row.remove();
                recalculateTotalInvestment();
            },
        });
        row.appendChild(tickerInput);
        row.appendChild(amountInput);
        row.appendChild(removeBtn);
        return row;
    }

    function enterCustomDistribution(items) {
        isCustomDistribution = true;
        tickersInput.classList.add('hidden');
        btnCustomizeDist.classList.add('hidden');
        customAmountsContainer.classList.remove('hidden');
        btnCancelCustomDist.classList.remove('hidden');
        investmentInput.readOnly = true;
        investmentInput.style.opacity = '0.7';
        clearNode(customAmountsContainer);

        items.forEach(item => {
            customAmountsContainer.appendChild(createTickerRow(item.ticker, item.amount));
        });

        const addBtn = el('button', {
            type: 'button',
            text: '+ Add Holding',
            className: 'secondary-btn',
            style: { width: '100%', marginTop: '4px', padding: '0.45rem', fontSize: '0.82rem' },
            onclick: () => {
                customAmountsContainer.insertBefore(createTickerRow('', 10000), addBtn);
            },
        });
        customAmountsContainer.appendChild(addBtn);
        recalculateTotalInvestment();
    }

    function exitCustomDistribution() {
        isCustomDistribution = false;
        tickersInput.classList.remove('hidden');
        btnCustomizeDist.classList.remove('hidden');
        customAmountsContainer.classList.add('hidden');
        btnCancelCustomDist.classList.add('hidden');
        investmentInput.readOnly = false;
        investmentInput.style.opacity = '1';

        const names = [];
        customAmountsContainer.querySelectorAll('.custom-dist-ticker').forEach(inp => {
            const v = inp.value.trim().toUpperCase();
            if (v) names.push(v);
        });
        if (names.length > 0) {
            tickersInput.value = [...new Set(names)].join(', ');
            store.setState({ tickers: [...new Set(names)], tickerAmounts: null });
        }
    }

    presetSelect.addEventListener('change', (e) => {
        if (e.target.value === 'custom') {
            customTickersGroup.classList.remove('hidden');
        } else {
            customTickersGroup.classList.add('hidden');
            if (isCustomDistribution) exitCustomDistribution();
            tickersInput.value = e.target.value;
            const list = e.target.value.split(',').map(t => t.trim().toUpperCase()).filter(Boolean);
            store.setState({ tickers: list, tickerAmounts: null });
            if (e.target.value.includes('.NS')) currencySelect.value = 'INR';
            else currencySelect.value = 'USD';
            store.setState({ currency: currencySelect.value });
        }
    });

    quickIndianBtn?.addEventListener('click', () => {
        if (isCustomDistribution) exitCustomDistribution();
        tickersInput.value = '^NSEI, ^NSEBANK, RELIANCE.NS, TCS.NS';
        currencySelect.value = 'INR';
        store.setState({ tickers: ['^NSEI', '^NSEBANK', 'RELIANCE.NS', 'TCS.NS'], currency: 'INR', tickerAmounts: null });
    });

    quickCryptoBtn?.addEventListener('click', () => {
        if (isCustomDistribution) exitCustomDistribution();
        tickersInput.value = 'BTC-USD, ETH-USD';
        currencySelect.value = 'USD';
        store.setState({ tickers: ['BTC-USD', 'ETH-USD'], currency: 'USD', tickerAmounts: null });
    });

    currencySelect.addEventListener('change', () => {
        store.setState({ currency: currencySelect.value });
    });

    const validateDuration = () => {
        let max = 3;
        if (durationUnit.value === 'months') max = 36;
        if (durationUnit.value === 'days') max = 756;
        durationVal.max = String(max);
        if (parseInt(durationVal.value, 10) > max) {
            durationWarning.classList.remove('hidden');
            durationVal.value = String(max);
        } else {
            durationWarning.classList.add('hidden');
        }
    };
    durationVal.addEventListener('input', validateDuration);
    durationUnit.addEventListener('change', validateDuration);

    varSlider.addEventListener('input', (e) => {
        varValueDisplay.textContent = e.target.value;
    });

    btnCustomizeDist.addEventListener('click', () => {
        const tickers = [...new Set(tickersInput.value.split(',').map(t => t.trim().toUpperCase()).filter(Boolean))];
        const total = parseFloat(investmentInput.value) || 100000;
        const per = tickers.length > 0 ? Math.round((total / tickers.length) * 100) / 100 : total;
        enterCustomDistribution(tickers.map(t => ({ ticker: t, amount: per })));
    });

    btnCancelCustomDist.addEventListener('click', exitCustomDistribution);

    setupCsvDropZone('portfolio-drop-zone', 'portfolio-csv-input', 'portfolio-csv-status', csvModalApi, (result) => {
        enterCustomDistribution(result.items);
        if (result.isIndian) {
            currencySelect.value = 'INR';
            if (preferNseCheck) preferNseCheck.checked = true;
        }
        const amounts = {};
        for (const it of result.items) amounts[it.ticker] = (amounts[it.ticker] || 0) + it.amount;
        store.setState({
            tickers: result.items.map(i => i.ticker),
            tickerAmounts: amounts,
            currency: currencySelect.value,
        });
        if (result.warnings?.length) {
            renderWarningBanner(warningsBox, result.warnings);
        }
    });

    function renderComponentRiskTable(container, rows, currency) {
        clearNode(container);
        const table = el('table', { className: 'data-table' });
        table.appendChild(el('thead', {}, [
            el('tr', {}, [
                el('th', { text: 'Holding' }),
                el('th', { text: 'Weight' }),
                el('th', { text: 'Ann. Vol' }),
                el('th', { text: 'Component CVaR' }),
                el('th', { text: 'Risk Share' }),
            ]),
        ]));
        const tbody = el('tbody');
        for (const r of rows || []) {
            tbody.appendChild(el('tr', {}, [
                el('td', { className: 'mono', text: r.ticker }),
                el('td', { className: 'mono', text: `${r.weight_pct.toFixed(1)}%` }),
                el('td', { className: 'mono', text: `${r.standalone_vol_pct.toFixed(1)}%` }),
                el('td', { className: 'mono text-danger', text: formatCurrency(r.component_cvar, currency) }),
                el('td', { className: 'mono', text: `${r.risk_contribution_pct.toFixed(1)}%` }),
            ]));
        }
        table.appendChild(tbody);
        container.appendChild(table);
    }

    function renderStressTests(container, tests, currency) {
        clearNode(container);
        for (const st of tests || []) {
            container.appendChild(el('div', { className: 'stress-card' }, [
                el('div', { className: 'stress-header' }, [
                    el('span', { className: 'stress-name', text: st.scenario }),
                    el('span', { className: 'badge badge-danger', text: `-${st.estimated_loss_pct.toFixed(1)}%` }),
                ]),
                el('p', { className: 'stress-desc', text: st.description }),
                el('div', { className: 'stress-metrics mono' }, [
                    el('span', { text: `Loss: ${formatCurrency(st.estimated_loss, currency)}` }),
                    el('span', { text: `Est. Value: ${formatCurrency(st.stressed_value, currency)}` }),
                ]),
            ]));
        }
    }

    async function fetchNarration(simData, currency) {
        advisorText.textContent = 'Generating concise risk narration...';
        if (advisorMeta) advisorMeta.textContent = 'Analyzing...';
        try {
            const resp = await apiRequest('portfolio-advise', '/api/advise', {
                method: 'POST',
                body: JSON.stringify({
                    tickers: simData.tickers,
                    initial_investment: simData.initial_investment,
                    expected_value: simData.expected_value,
                    floor_value: simData.floor_value,
                    var_loss: simData.var_loss,
                    cvar_loss: simData.cvar_loss,
                    var_percentile: simData.var_percentile_requested,
                    num_days: simData.num_days,
                    currency,
                    model: simData.model,
                    annualized_volatility_pct: simData.annualized_volatility_pct,
                    prob_loss_pct: simData.prob_loss_pct,
                }),
            }, 18000);
            advisorText.textContent = resp.advice;
            if (advisorMeta) advisorMeta.textContent = `Source: ${resp.provider_used} (${resp.model_used})`;
        } catch (err) {
            if (err.isAbort) return;
            advisorText.textContent = 'Quantitative metrics loaded above. AI narration is temporarily unavailable.';
            if (advisorMeta) advisorMeta.textContent = 'Narration unavailable';
        }
    }

    exportCsvBtn?.addEventListener('click', () => {
        if (!lastResult) return;
        const header = 'Day,Mean_Path,Median_Path,Worst_Floor_Path,Best_Upper_Path\n';
        const rows = lastResult.mean_path.map((_, i) => [
            i,
            lastResult.mean_path[i].toFixed(2),
            (lastResult.median_path?.[i] ?? lastResult.mean_path[i]).toFixed(2),
            lastResult.worst_path[i].toFixed(2),
            lastResult.best_path[i].toFixed(2),
        ].join(','));
        downloadBlob(header + rows.join('\n'), 'omniquant_simulation_paths.csv', 'text/csv;charset=utf-8;');
    });

    shareBtn?.addEventListener('click', async () => {
        const url = store.buildShareUrl('risk');
        try {
            await navigator.clipboard.writeText(url);
            showToast('Shareable analysis link copied to clipboard.', 'success');
        } catch (_) {
            showToast(`Share URL: ${url}`, 'info', 6000);
        }
    });

    runBtn.addEventListener('click', async () => {
        renderInlineError(errorBox, '');
        let tickers = [];
        let tickerAmounts = null;

        if (isCustomDistribution) {
            tickerAmounts = {};
            const rows = customAmountsContainer.querySelectorAll('.custom-dist-row');
            rows.forEach(row => {
                const t = row.querySelector('.custom-dist-ticker').value.trim().toUpperCase();
                const a = parseFloat(row.querySelector('.custom-dist-amount').value);
                if (t && Number.isFinite(a) && a > 0) {
                    tickerAmounts[t] = (tickerAmounts[t] || 0) + a;
                }
            });
            tickers = Object.keys(tickerAmounts);
        } else {
            tickers = [...new Set(tickersInput.value.split(',').map(t => t.trim().toUpperCase()).filter(Boolean))];
        }

        if (tickers.length === 0) {
            renderInlineError(errorBox, 'Enter at least one valid ticker with a positive allocation.');
            return;
        }
        if (tickers.length > 25) {
            renderInlineError(errorBox, 'Maximum 25 holdings supported per simulation.');
            return;
        }

        const investment = parseFloat(investmentInput.value);
        if (!Number.isFinite(investment) || investment <= 0) {
            renderInlineError(errorBox, 'Initial investment must be a positive number.');
            return;
        }

        const confidence = parseInt(varSlider.value, 10);
        const percentile = 100 - confidence;
        let numDays = parseInt(durationVal.value, 10) || 252;
        if (durationUnit.value === 'years') numDays *= 252;
        else if (durationUnit.value === 'months') numDays *= 21;
        if (numDays > 756 || numDays < 1) {
            renderInlineError(errorBox, 'Duration must be between 1 and 756 trading days (3 years).');
            return;
        }

        const currency = currencySelect.value;
        const seedRaw = seedInput?.value.trim();
        const seedVal = seedRaw ? parseInt(seedRaw, 10) : null;

        store.setState({ tickers, tickerAmounts, currency });

        runBtn.disabled = true;
        document.getElementById('simulated-tickers-display').textContent = tickers.join(', ');
        loadingDiv.classList.remove('hidden');
        placeholder.classList.add('hidden');
        resultsContainer.classList.add('hidden');

        try {
            const payload = {
                tickers,
                ticker_amounts: tickerAmounts,
                initial_investment: investment,
                currency,
                var_percentile: percentile,
                num_days: numDays,
                num_simulations: parseInt(simsCountSelect?.value || '2000', 10),
                model: modelSelect?.value || 'gbm',
                drift_model: driftSelect?.value || 'shrinkage',
                rebalance_mode: rebalanceSelect?.value || 'buy_and_hold',
                antithetic: true,
                prefer_nse: Boolean(preferNseCheck?.checked),
            };
            if (seedVal !== null && Number.isFinite(seedVal) && seedVal >= 0) {
                payload.seed = seedVal;
            }

            const data = await apiRequest('portfolio-sim', '/api/simulate', {
                method: 'POST',
                body: JSON.stringify(payload),
            });
            lastResult = data;
            store.setState({ lastSimulation: data });

            // Populate KPI ribbon — VaR LOSS clearly separated from Projected Floor Value!
            document.getElementById('expected-value').textContent = formatCurrency(data.expected_value, currency);
            document.getElementById('median-value').textContent = `Median: ${formatCurrency(data.median_value, currency)}`;
            document.getElementById('var-confidence-label').textContent = String(confidence);
            document.getElementById('var-loss-value').textContent = `${formatCurrency(data.var_loss, currency)} (${data.var_loss_pct.toFixed(1)}%)`;
            document.getElementById('var-floor-sub').textContent = `Floor Value: ${formatCurrency(data.floor_value, currency)}`;
            document.getElementById('cvar-loss-value').textContent = `${formatCurrency(data.cvar_loss, currency)} (${data.cvar_loss_pct.toFixed(1)}%)`;
            document.getElementById('cvar-floor-sub').textContent = `Avg Tail Value: ${formatCurrency(data.cvar_value, currency)}`;
            document.getElementById('prob-loss-value').textContent = `${data.prob_loss_pct.toFixed(1)}%`;
            document.getElementById('max-dd-sub').textContent = `Exp. Max DD: ${data.expected_max_drawdown_pct.toFixed(1)}%`;
            document.getElementById('sharpe-value').textContent = data.sharpe_ratio.toFixed(2);
            document.getElementById('sortino-sub').textContent = `Sortino: ${data.sortino_ratio.toFixed(2)} · Vol: ${data.annualized_volatility_pct.toFixed(1)}%`;

            // Metadata line
            const fxEntries = Object.entries(data.fx_rates_used || {}).map(([k, v]) => `${k}=${v.toFixed(2)}`);
            const metaLine = document.getElementById('sim-metadata');
            if (metaLine) {
                metaLine.textContent = [
                    `Data: ${data.data_timestamp}`,
                    `Model: ${data.model} (${data.drift_model}, ${data.rebalance_mode})`,
                    `Paths: ${data.num_simulations}`,
                    `Seed: ${data.simulation_seed}`,
                    `SE: ±${formatCurrency(data.mc_std_error, currency)}`,
                    fxEntries.length ? `FX: ${fxEntries.join(', ')}` : null,
                ].filter(Boolean).join('  ·  ');
            }

            renderWarningBanner(warningsBox, data.warnings || []);
            renderSimulationChart('simulationChart', data, currency);
            renderHistogramChart('histogramChart', data.histogram, data.initial_investment, data.floor_value, currency);
            renderCorrelationHeatmap(document.getElementById('correlation-heatmap'), data.correlation_matrix);
            renderComponentRiskTable(document.getElementById('component-risk-table'), data.component_risk, currency);
            renderStressTests(document.getElementById('stress-tests-grid'), data.stress_tests, currency);

            // Show quantitative results IMMEDIATELY before slow AI narration!
            resultsContainer.classList.remove('hidden');
            fetchNarration(data, currency);
        } catch (err) {
            if (err.isAbort) return;
            renderInlineError(errorBox, err.message);
            showToast(err.message, 'error');
            placeholder.classList.remove('hidden');
        } finally {
            runBtn.disabled = false;
            loadingDiv.classList.add('hidden');
        }
    });

    // React if route query updates tickers
    store.subscribe((state) => {
        if (state.activeTab === 'risk' && !isCustomDistribution && document.activeElement !== tickersInput) {
            if (state.tickers.join(', ') !== tickersInput.value && state.tickers.length > 0) {
                tickersInput.value = state.tickers.join(', ');
            }
        }
    });
}
