/**
 * Chart.js visualizers with dynamic INR/USD formatting and institutional dark styling.
 */

import { clearNode, el, formatCompactCurrency, formatCurrency } from './utils.js';

let simChart = null;
let histChart = null;
let optionsChart = null;
let strategyChart = null;

export function renderSimulationChart(canvasId, data, currency) {
    const ctx = document.getElementById(canvasId)?.getContext('2d');
    if (!ctx || typeof Chart === 'undefined') return;
    if (simChart) simChart.destroy();

    const paths = data.sampled_paths || [];
    const numDays = paths.length;
    const labels = Array.from({ length: numDays }, (_, i) => `D${i}`);
    const numSamples = paths[0] ? paths[0].length : 0;
    const datasets = [];

    for (let s = 0; s < numSamples; s++) {
        datasets.push({
            label: `Sim ${s + 1}`,
            data: paths.map(row => row[s]),
            borderColor: 'rgba(148, 163, 184, 0.08)',
            borderWidth: 1,
            pointRadius: 0,
            pointHoverRadius: 0,
            pointHitRadius: 0,
            fill: false,
            tension: 0.1,
        });
    }

    const conf = Math.round(data.confidence_level || (100 - data.var_percentile_requested));
    datasets.push({
        label: `Best (${conf}% Upper)`,
        data: data.best_path,
        borderColor: '#10b981',
        borderWidth: 2.5,
        pointRadius: 0,
        fill: false,
        tension: 0.12,
    });
    datasets.push({
        label: 'Expected (Mean)',
        data: data.mean_path,
        borderColor: '#d9a441',
        borderDash: [6, 4],
        borderWidth: 2.5,
        pointRadius: 0,
        fill: false,
        tension: 0.12,
    });
    if (data.median_path) {
        datasets.push({
            label: 'Median (50th)',
            data: data.median_path,
            borderColor: '#38bdf8',
            borderWidth: 2,
            pointRadius: 0,
            fill: false,
            tension: 0.12,
        });
    }
    datasets.push({
        label: `Floor (${conf}% VaR)`,
        data: data.worst_path,
        borderColor: '#ef4444',
        borderWidth: 2.5,
        pointRadius: 0,
        fill: false,
        tension: 0.12,
    });

    simChart = new Chart(ctx, {
        type: 'line',
        data: { labels, datasets },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            interaction: { mode: 'index', axis: 'x', intersect: false },
            plugins: {
                legend: {
                    labels: {
                        color: '#cbd5e1',
                        filter: (item) => !item.text.startsWith('Sim '),
                    },
                },
                tooltip: {
                    filter: (item) => !item.dataset.label.startsWith('Sim '),
                    callbacks: {
                        label: (c) => `${c.dataset.label}: ${formatCurrency(c.parsed.y, currency)}`,
                    },
                },
            },
            scales: {
                x: {
                    grid: { color: 'rgba(255, 255, 255, 0.04)' },
                    ticks: { color: '#94a3b8', maxTicksLimit: 12 },
                },
                y: {
                    grid: { color: 'rgba(255, 255, 255, 0.05)' },
                    ticks: {
                        color: '#94a3b8',
                        callback: (val) => formatCompactCurrency(val, currency),
                    },
                },
            },
        },
    });
}

export function renderHistogramChart(canvasId, histogram, initialInvestment, floorValue, currency) {
    const ctx = document.getElementById(canvasId)?.getContext('2d');
    if (!ctx || typeof Chart === 'undefined' || !histogram) return;
    if (histChart) histChart.destroy();

    const { counts, edges } = histogram;
    const labels = counts.map((_, i) => formatCompactCurrency((edges[i] + edges[i + 1]) / 2, currency));
    const colors = counts.map((_, i) => {
        const mid = (edges[i] + edges[i + 1]) / 2;
        if (mid <= floorValue) return 'rgba(239, 68, 68, 0.78)';
        if (mid < initialInvestment) return 'rgba(245, 158, 11, 0.7)';
        return 'rgba(16, 185, 129, 0.72)';
    });

    histChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels,
            datasets: [{
                label: 'Simulated Outcomes',
                data: counts,
                backgroundColor: colors,
                borderWidth: 0,
                borderRadius: 3,
            }],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: {
                legend: { display: false },
                tooltip: {
                    callbacks: {
                        title: (items) => {
                            const i = items[0].dataIndex;
                            return `${formatCompactCurrency(edges[i], currency)} – ${formatCompactCurrency(edges[i + 1], currency)}`;
                        },
                        label: (c) => `${c.parsed.y} paths`,
                    },
                },
            },
            scales: {
                x: {
                    grid: { display: false },
                    ticks: { color: '#94a3b8', maxTicksLimit: 8, maxRotation: 0 },
                },
                y: {
                    grid: { color: 'rgba(255, 255, 255, 0.05)' },
                    ticks: { color: '#94a3b8' },
                },
            },
        },
    });
}

export function renderCorrelationHeatmap(container, corrMatrix) {
    if (!container || !corrMatrix || !corrMatrix.tickers?.length) return;
    clearNode(container);
    const { tickers, values } = corrMatrix;
    const n = tickers.length;

    const table = el('table', { className: 'heatmap-table' });
    const thead = el('thead');
    const hrow = el('tr');
    hrow.appendChild(el('th', { text: '' }));
    for (const t of tickers) {
        hrow.appendChild(el('th', { text: t.replace(/\.NS$/, '') }));
    }
    thead.appendChild(hrow);
    table.appendChild(thead);

    const tbody = el('tbody');
    for (let i = 0; i < n; i++) {
        const tr = el('tr');
        tr.appendChild(el('th', { text: tickers[i].replace(/\.NS$/, '') }));
        for (let j = 0; j < n; j++) {
            const v = Number(values[i][j]);
            const alpha = Math.min(0.85, Math.abs(v) * 0.78 + 0.08);
            const bg = v >= 0
                ? `rgba(6, 182, 212, ${alpha.toFixed(2)})`
                : `rgba(239, 68, 68, ${alpha.toFixed(2)})`;
            const td = el('td', {
                text: v.toFixed(2),
                style: { backgroundColor: bg, color: '#f8fafc' },
                title: `${tickers[i]} vs ${tickers[j]}: ${v.toFixed(3)}`,
            });
            tr.appendChild(td);
        }
        tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    container.appendChild(table);
}

export function renderOptionsPayoffChart(canvasId, payoffData, viewMode, curveType, currency) {
    const ctx = document.getElementById(canvasId)?.getContext('2d');
    if (!ctx || typeof Chart === 'undefined' || !payoffData) return;
    if (optionsChart) optionsChart.destroy();

    const isPnl = curveType === 'pnl';
    const datasets = [];

    if (viewMode === 'call' || viewMode === 'combined') {
        datasets.push({
            label: isPnl ? 'Call Net P&L (Today)' : 'Call Value (Today)',
            data: isPnl ? payoffData.call_pnl_current : payoffData.call_current,
            borderColor: '#38bdf8',
            borderWidth: 2,
            tension: 0.2,
            pointRadius: 0,
        });
        datasets.push({
            label: isPnl ? 'Call Net P&L (Expiry)' : 'Call Payoff (Expiry)',
            data: isPnl ? payoffData.call_pnl_expiry : payoffData.call_expiry,
            borderColor: '#38bdf8',
            borderDash: [5, 5],
            borderWidth: 2,
            tension: 0,
            pointRadius: 0,
        });
    }

    if (viewMode === 'put' || viewMode === 'combined') {
        datasets.push({
            label: isPnl ? 'Put Net P&L (Today)' : 'Put Value (Today)',
            data: isPnl ? payoffData.put_pnl_current : payoffData.put_current,
            borderColor: '#ef4444',
            borderWidth: 2,
            tension: 0.2,
            pointRadius: 0,
        });
        datasets.push({
            label: isPnl ? 'Put Net P&L (Expiry)' : 'Put Payoff (Expiry)',
            data: isPnl ? payoffData.put_pnl_expiry : payoffData.put_expiry,
            borderColor: '#ef4444',
            borderDash: [5, 5],
            borderWidth: 2,
            tension: 0,
            pointRadius: 0,
        });
    }

    if (isPnl) {
        datasets.push({
            label: 'Breakeven (0)',
            data: payoffData.s_range.map(() => 0),
            borderColor: 'rgba(255, 255, 255, 0.25)',
            borderDash: [2, 4],
            borderWidth: 1,
            pointRadius: 0,
        });
    }

    optionsChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: payoffData.s_range.map(v => formatCompactCurrency(v, currency)),
            datasets,
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: {
                    labels: {
                        color: '#cbd5e1',
                        filter: (item) => item.text !== 'Breakeven (0)',
                    },
                },
                tooltip: {
                    filter: (item) => item.dataset.label !== 'Breakeven (0)',
                    callbacks: {
                        label: (c) => `${c.dataset.label}: ${formatCurrency(c.parsed.y, currency)}`,
                    },
                },
            },
            scales: {
                x: { grid: { color: 'rgba(255, 255, 255, 0.04)' }, ticks: { color: '#94a3b8', maxTicksLimit: 10 } },
                y: {
                    grid: { color: 'rgba(255, 255, 255, 0.05)' },
                    ticks: { color: '#94a3b8', callback: (v) => formatCompactCurrency(v, currency) },
                },
            },
        },
    });
}

export function renderStrategyChart(canvasId, strategyData, currency) {
    const ctx = document.getElementById(canvasId)?.getContext('2d');
    if (!ctx || typeof Chart === 'undefined' || !strategyData) return;
    if (strategyChart) strategyChart.destroy();

    strategyChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: strategyData.s_range.map(v => formatCompactCurrency(v, currency)),
            datasets: [
                {
                    label: 'Strategy Net P&L (Today)',
                    data: strategyData.pnl_current,
                    borderColor: '#d9a441',
                    borderWidth: 2,
                    tension: 0.15,
                    pointRadius: 0,
                },
                {
                    label: 'Strategy Net P&L (Expiry)',
                    data: strategyData.pnl_expiry,
                    borderColor: '#10b981',
                    borderDash: [5, 4],
                    borderWidth: 2.5,
                    tension: 0,
                    pointRadius: 0,
                },
                {
                    label: 'Zero Line',
                    data: strategyData.s_range.map(() => 0),
                    borderColor: 'rgba(255, 255, 255, 0.25)',
                    borderDash: [2, 4],
                    borderWidth: 1,
                    pointRadius: 0,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: {
                    labels: {
                        color: '#cbd5e1',
                        filter: (item) => item.text !== 'Zero Line',
                    },
                },
                tooltip: {
                    filter: (item) => item.dataset.label !== 'Zero Line',
                    callbacks: {
                        label: (c) => `${c.dataset.label}: ${formatCurrency(c.parsed.y, currency)}`,
                    },
                },
            },
            scales: {
                x: { grid: { color: 'rgba(255, 255, 255, 0.04)' }, ticks: { color: '#94a3b8', maxTicksLimit: 10 } },
                y: {
                    grid: { color: 'rgba(255, 255, 255, 0.05)' },
                    ticks: { color: '#94a3b8', callback: (v) => formatCompactCurrency(v, currency) },
                },
            },
        },
    });
}
