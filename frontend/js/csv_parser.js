/**
 * Broker CSV ingestion engine (Zerodha Kite, Groww, Standard Ticker/Amount, Ticker List).
 *
 * Key upgrades:
 * - Prioritizes CURRENT MARKET VALUE over historical cost basis for forward VaR weighting.
 * - Aggregates duplicate holdings by summing amounts instead of overwriting.
 * - Never silently flips negative amounts via Math.abs() or substitutes fake 10,000 values.
 * - Extracts Groww ISINs and resolves them via backend /api/symbols/resolve.
 * - Safe DOM-only error diagnostics (eliminates DOM XSS).
 */

import { apiRequest, clearNode, downloadBlob, el } from './utils.js';

export function tokenizeCSVLine(line) {
    const result = [];
    let cur = '';
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
        const char = line[i];
        if (char === '"') {
            if (inQuotes && line[i + 1] === '"') {
                cur += '"';
                i++;
            } else {
                inQuotes = !inQuotes;
            }
        } else if (char === ',' && !inQuotes) {
            result.push(cur.trim());
            cur = '';
        } else {
            cur += char;
        }
    }
    result.push(cur.trim());
    return result;
}

const KNOWN_INDIAN_FALLBACK = {
    'RELIANCE INDUSTRIES': 'RELIANCE.NS',
    'RELIANCE': 'RELIANCE.NS',
    'TATA CONSULTANCY SERVICES': 'TCS.NS',
    'TCS': 'TCS.NS',
    'INFOSYS': 'INFY.NS',
    'INFY': 'INFY.NS',
    'HDFC BANK': 'HDFCBANK.NS',
    'ICICI BANK': 'ICICIBANK.NS',
    'STATE BANK OF INDIA': 'SBIN.NS',
    'SBI': 'SBIN.NS',
    'BHARTI AIRTEL': 'BHARTIARTL.NS',
    'LARSEN & TOUBRO': 'LT.NS',
    'L&T': 'LT.NS',
    'ITC': 'ITC.NS',
    'KOTAK MAHINDRA BANK': 'KOTAKBANK.NS',
    'HINDUSTAN UNILEVER': 'HINDUNILVR.NS',
    'AXIS BANK': 'AXISBANK.NS',
    'BAJAJ FINANCE': 'BAJFINANCE.NS',
    'ASIAN PAINTS': 'ASIANPAINT.NS',
    'MARUTI SUZUKI': 'MARUTI.NS',
    'MAHINDRA & MAHINDRA': 'M&M.NS',
    'M&M': 'M&M.NS',
    'TRENT': 'TRENT.NS',
    'TATA MOTORS': 'TATAMOTORS.NS',
    'SUN PHARMA': 'SUNPHARMA.NS',
    'TITAN COMPANY': 'TITAN.NS',
    'TITAN': 'TITAN.NS',
    'WIPRO': 'WIPRO.NS',
    'NTPC': 'NTPC.NS',
    'POWER GRID': 'POWERGRID.NS',
    'TATA STEEL': 'TATASTEEL.NS',
    'ZOMATO': 'ETERNAL.NS',
    'ETERNAL': 'ETERNAL.NS',
    'DMART': 'DMART.NS',
    'AVENUE SUPERMARTS': 'DMART.NS',
    'PIDILITE INDUSTRIES': 'PIDILITIND.NS',
    'ULTRATECH CEMENT': 'ULTRACEMCO.NS',
    'HAL': 'HAL.NS',
    'BEL': 'BEL.NS',
    'INDIGO': 'INDIGO.NS',
};

function isSummaryRow(raw) {
    if (!raw) return true;
    return /^(TOTAL|GRAND TOTAL|SUBTOTAL|NET|SUMMARY|PORTFOLIO TOTAL|DISCLAIMER)$/i.test(raw.trim());
}

export function normalizeTickerLocal(raw, isIndianBroker = false) {
    if (!raw || isSummaryRow(raw)) return '';
    let symbol = raw.trim().toUpperCase().replace(/^["'[]+|["'\]]+$/g, '');
    if (!symbol) return '';
    if (symbol.startsWith('NSE:')) return `${symbol.slice(4)}.NS`.replace(/\.NS\.NS$/, '.NS');
    if (symbol.startsWith('BSE:')) return `${symbol.slice(4)}.BO`.replace(/\.BO\.BO$/, '.BO');
    const cleanName = symbol.replace(/\s+(LTD|LIMITED|PVT|PRIVATE|CORP|CORPORATION|INC)\.?$/i, '').trim();
    if (KNOWN_INDIAN_FALLBACK[cleanName]) return KNOWN_INDIAN_FALLBACK[cleanName];
    if (isIndianBroker && /^[A-Z0-9&-]{2,15}$/.test(symbol) && !symbol.includes('.') && !symbol.startsWith('^')) {
        return `${symbol}.NS`;
    }
    return symbol;
}

/**
 * Parse signed numeric value (strips ₹, $, commas, spaces).
 * Returns null when blank/unparseable or negative (so callers flag issues explicitly).
 */
export function parsePositiveAmount(raw) {
    if (raw === undefined || raw === null) return null;
    const str = String(raw).replace(/[₹$,\s]/g, '').trim();
    if (!str) return null;
    const val = Number(str);
    if (!Number.isFinite(val) || val <= 0) return null;
    return val;
}

function aggregateItems(rawItems) {
    const map = new Map();
    for (const item of rawItems) {
        if (!item.ticker) continue;
        const prev = map.get(item.ticker);
        if (prev) {
            prev.amount = Math.round((prev.amount + item.amount) * 100) / 100;
            prev.duplicates += 1;
        } else {
            map.set(item.ticker, {
                ticker: item.ticker,
                rawName: item.rawName || item.ticker,
                isin: item.isin || null,
                amount: Math.round(item.amount * 100) / 100,
                duplicates: 1,
            });
        }
    }
    return Array.from(map.values());
}

class ZerodhaKiteParser {
    constructor() { this.name = 'Zerodha Kite'; this.isIndian = true; }
    canParse(headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const hasInstrument = h.some(c => c === 'instrument' || c === 'symbol' || c === 'trading symbol');
        const hasQty = h.some(c => c.startsWith('qty') || c === 'quantity');
        const hasVal = h.some(c => c.includes('cur. val') || c.includes('cur val') || c === 'ltp' || c.includes('avg') || c.includes('cost'));
        return hasInstrument && (hasQty || hasVal);
    }
    parse(rows, headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const instIdx = h.findIndex(c => c === 'instrument' || c === 'symbol' || c === 'trading symbol');
        const isinIdx = h.findIndex(c => c === 'isin');
        const qtyIdx = h.findIndex(c => c.startsWith('qty') || c === 'quantity');
        const ltpIdx = h.findIndex(c => c === 'ltp' || c.includes('last price'));
        const curValIdx = h.findIndex(c => c === 'cur. val' || c === 'cur val' || c === 'current value');
        const costIdx = h.findIndex(c => c.includes('avg') || c.includes('cost'));

        const items = [];
        const warnings = [];
        let basisUsed = 'market_value';

        for (const row of rows) {
            const rawName = instIdx >= 0 ? row[instIdx] : '';
            if (!rawName || isSummaryRow(rawName)) continue;
            const isin = isinIdx >= 0 && row[isinIdx] ? row[isinIdx].trim().toUpperCase() : null;
            const qty = qtyIdx >= 0 ? parsePositiveAmount(row[qtyIdx]) : null;
            const ltp = ltpIdx >= 0 ? parsePositiveAmount(row[ltpIdx]) : null;
            const curVal = curValIdx >= 0 ? parsePositiveAmount(row[curValIdx]) : null;
            const cost = costIdx >= 0 ? parsePositiveAmount(row[costIdx]) : null;

            // Prioritize current market exposure for forward VaR.
            let amount = curVal;
            if (amount === null && qty !== null && ltp !== null) amount = qty * ltp;
            if (amount === null && qty !== null && cost !== null) {
                amount = qty * cost;
                basisUsed = 'cost_basis_fallback';
            }
            if (amount === null) {
                warnings.push(`Skipped "${rawName}": missing or non-positive market value.`);
                continue;
            }
            items.push({ rawName, isin, ticker: normalizeTickerLocal(rawName, true), amount });
        }
        if (basisUsed === 'cost_basis_fallback') {
            warnings.push('No Current Value / LTP column found; fell back to cost basis (Qty × Avg. cost).');
        }
        return { items, warnings, isIndian: true };
    }
}

class GrowwParser {
    constructor() { this.name = 'Groww'; this.isIndian = true; }
    canParse(headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const hasName = h.some(c => c.includes('stock name') || c.includes('instrument name') || c.includes('company name') || c === 'isin');
        const hasVal = h.some(c => c.includes('current value') || c.includes('invested value') || c.includes('average price') || c.includes('avg price'));
        return hasName && hasVal;
    }
    parse(rows, headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        let nameIdx = h.findIndex(c => c === 'symbol' || c === 'trading symbol');
        if (nameIdx < 0) nameIdx = h.findIndex(c => c.includes('stock name') || c.includes('instrument name') || c.includes('company name'));
        const isinIdx = h.findIndex(c => c === 'isin');
        const curValIdx = h.findIndex(c => c.includes('current value') || c === 'current val' || c === 'cur. val');
        const investedIdx = h.findIndex(c => c.includes('invested value') || c === 'invested');
        const qtyIdx = h.findIndex(c => c === 'quantity' || c.startsWith('qty'));
        const avgPriceIdx = h.findIndex(c => c.includes('average price') || c.includes('avg price'));

        const items = [];
        const warnings = [];
        let basisUsed = 'market_value';

        for (const row of rows) {
            const rawName = nameIdx >= 0 ? row[nameIdx] : '';
            if (!rawName || isSummaryRow(rawName)) continue;
            const isin = isinIdx >= 0 && row[isinIdx] ? row[isinIdx].trim().toUpperCase() : null;
            const curVal = curValIdx >= 0 ? parsePositiveAmount(row[curValIdx]) : null;
            const invested = investedIdx >= 0 ? parsePositiveAmount(row[investedIdx]) : null;
            const qty = qtyIdx >= 0 ? parsePositiveAmount(row[qtyIdx]) : null;
            const avg = avgPriceIdx >= 0 ? parsePositiveAmount(row[avgPriceIdx]) : null;

            let amount = curVal;
            if (amount === null && invested !== null) {
                amount = invested;
                basisUsed = 'cost_basis_fallback';
            } else if (amount === null && qty !== null && avg !== null) {
                amount = qty * avg;
                basisUsed = 'cost_basis_fallback';
            }
            if (amount === null) {
                warnings.push(`Skipped "${rawName}": missing or non-positive market value.`);
                continue;
            }
            items.push({ rawName, isin, ticker: normalizeTickerLocal(rawName, true), amount });
        }
        if (basisUsed === 'cost_basis_fallback') {
            warnings.push('No Current Value column found; fell back to invested cost basis.');
        }
        return { items, warnings, isIndian: true };
    }
}

class StandardCSVParser {
    constructor() { this.name = 'Standard (Ticker, Amount)'; this.isIndian = false; }
    canParse(headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const hasTicker = h.some(c => ['ticker', 'tickers', 'symbol', 'symbols', 'stock', 'stocks', 'asset'].includes(c));
        const hasAmt = h.some(c => ['amount', 'investment', 'invested', 'value', 'weight', 'allocation', 'qty', 'shares'].includes(c));
        return hasTicker && hasAmt;
    }
    parse(rows, headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const tickerIdx = h.findIndex(c => ['ticker', 'tickers', 'symbol', 'symbols', 'stock', 'stocks', 'asset'].includes(c));
        const amtIdx = h.findIndex(c => ['amount', 'investment', 'invested', 'value', 'weight', 'allocation', 'qty', 'shares'].includes(c));

        const items = [];
        const warnings = [];
        for (const row of rows) {
            const rawName = tickerIdx >= 0 ? row[tickerIdx] : '';
            if (!rawName || isSummaryRow(rawName)) continue;
            const amount = amtIdx >= 0 ? parsePositiveAmount(row[amtIdx]) : null;
            if (amount === null) {
                warnings.push(`Skipped "${rawName}": amount must be a positive number.`);
                continue;
            }
            items.push({ rawName, isin: null, ticker: normalizeTickerLocal(rawName, false), amount });
        }
        return { items, warnings, isIndian: false };
    }
}

class SingleColumnTickersParser {
    constructor() { this.name = 'Ticker List'; this.isIndian = false; }
    canParse(headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        return h.some(c => ['ticker', 'tickers', 'symbol', 'symbols', 'stock', 'stocks', 'instrument'].includes(c));
    }
    parse(rows, headers) {
        const h = headers.map(s => s.toLowerCase().trim());
        const idx = h.findIndex(c => ['ticker', 'tickers', 'symbol', 'symbols', 'stock', 'stocks', 'instrument'].includes(c));
        const items = [];
        for (const row of rows) {
            const rawName = idx >= 0 ? row[idx] : '';
            if (!rawName || isSummaryRow(rawName)) continue;
            const ticker = normalizeTickerLocal(rawName, false);
            if (ticker) items.push({ rawName, isin: null, ticker, amount: 10000 });
        }
        return { items, warnings: ['Ticker-only list imported with equal placeholder amounts (edit in Portfolio Risk if needed).'], isIndian: false };
    }
}

export class PortfolioCSVEngine {
    constructor() {
        this.parsers = [
            new ZerodhaKiteParser(),
            new GrowwParser(),
            new StandardCSVParser(),
            new SingleColumnTickersParser(),
        ];
    }

    parse(csvContent) {
        const rawLines = csvContent.split(/\r?\n/).map(l => l.trim()).filter(l => l.length > 0);
        if (rawLines.length === 0) {
            return { success: false, error: 'The uploaded CSV file is empty.', detectedHeaders: [] };
        }

        let headerIdx = -1;
        let detectedParser = null;
        let headers = [];

        for (let i = 0; i < Math.min(8, rawLines.length); i++) {
            const candidate = tokenizeCSVLine(rawLines[i]);
            for (const parser of this.parsers) {
                if (parser.canParse(candidate)) {
                    headerIdx = i;
                    detectedParser = parser;
                    headers = candidate;
                    break;
                }
            }
            if (detectedParser) break;
        }

        if (!detectedParser) {
            return {
                success: false,
                error: 'Unrecognized CSV format.',
                detectedHeaders: tokenizeCSVLine(rawLines[0]),
            };
        }

        const dataRows = [];
        for (let i = headerIdx + 1; i < rawLines.length; i++) {
            const tokens = tokenizeCSVLine(rawLines[i]);
            if (tokens.length >= 1) dataRows.push(tokens);
        }

        const { items, warnings, isIndian } = detectedParser.parse(dataRows, headers);
        if (items.length === 0) {
            return {
                success: false,
                error: `Detected format as ${detectedParser.name}, but no valid holding rows with positive values were found.`,
                detectedHeaders: headers,
            };
        }

        return {
            success: true,
            parserName: detectedParser.name,
            isIndian,
            items,
            warnings,
        };
    }

    async resolveWithBackend(parseResult) {
        if (!parseResult.success || !parseResult.isIndian) {
            return { ...parseResult, items: aggregateItems(parseResult.items) };
        }
        try {
            const resp = await apiRequest('symbols-resolve', '/api/symbols/resolve', {
                method: 'POST',
                body: JSON.stringify({
                    prefer_indian: true,
                    items: parseResult.items.map(it => ({ raw: it.rawName, isin: it.isin })),
                }),
            }, 8000);
            const resolvedItems = parseResult.items.map((it, idx) => {
                const match = resp.results && resp.results[idx];
                return {
                    ...it,
                    ticker: (match && match.resolved) ? match.resolved : it.ticker,
                };
            });
            return { ...parseResult, items: aggregateItems(resolvedItems) };
        } catch (_) {
            return { ...parseResult, items: aggregateItems(parseResult.items) };
        }
    }
}

export function initCsvModal() {
    const modal = document.getElementById('csv-guide-modal');
    const closeBtn = document.getElementById('btn-close-csv-modal');
    const dismissBtn = document.getElementById('btn-dismiss-csv-modal');
    const sampleBtn = document.getElementById('btn-download-sample-csv');
    const banner = document.getElementById('csv-diagnostic-banner');
    const msgEl = document.getElementById('csv-diagnostic-msg');

    function showModal(diagnosticBuilder = null) {
        if (!modal) return;
        clearNode(msgEl);
        if (diagnosticBuilder) {
            banner?.classList.remove('hidden');
            diagnosticBuilder(msgEl);
        } else {
            banner?.classList.add('hidden');
        }
        modal.classList.remove('hidden');
    }

    function hideModal() {
        modal?.classList.add('hidden');
    }

    closeBtn?.addEventListener('click', hideModal);
    dismissBtn?.addEventListener('click', hideModal);
    modal?.addEventListener('click', (e) => {
        if (e.target === modal) hideModal();
    });
    document.querySelectorAll('.btn-open-csv-guide').forEach(btn => {
        btn.addEventListener('click', (e) => {
            e.preventDefault();
            showModal(null);
        });
    });
    sampleBtn?.addEventListener('click', () => {
        const sampleCSV = 'Ticker,Amount\nRELIANCE.NS,50000\nTCS.NS,40000\nINFY.NS,35000\nHDFCBANK.NS,45000\nAAPL,30000\n';
        downloadBlob(sampleCSV, 'omniquant_sample_portfolio.csv', 'text/csv;charset=utf-8;');
    });

    return { showModal, hideModal };
}

export function setupCsvDropZone(dropZoneId, fileInputId, statusBannerId, modalApi, onParsedSuccess) {
    const dropZone = document.getElementById(dropZoneId);
    const fileInput = document.getElementById(fileInputId);
    const statusBanner = document.getElementById(statusBannerId);
    if (!dropZone || !fileInput) return;

    dropZone.addEventListener('click', () => fileInput.click());
    ['dragenter', 'dragover'].forEach(ev => {
        dropZone.addEventListener(ev, (e) => {
            e.preventDefault();
            e.stopPropagation();
            dropZone.classList.add('dragover');
        });
    });
    ['dragleave', 'drop'].forEach(ev => {
        dropZone.addEventListener(ev, (e) => {
            e.preventDefault();
            e.stopPropagation();
            dropZone.classList.remove('dragover');
        });
    });
    dropZone.addEventListener('drop', (e) => {
        const file = e.dataTransfer?.files?.[0];
        if (file) handleFile(file);
    });
    fileInput.addEventListener('change', (e) => {
        const file = e.target.files?.[0];
        if (file) {
            handleFile(file);
            fileInput.value = '';
        }
    });

    function showStatus(msg, isSuccess, onClickError = null) {
        if (!statusBanner) return;
        statusBanner.textContent = msg;
        statusBanner.className = `csv-status-banner ${isSuccess ? 'success' : 'error'}`;
        statusBanner.classList.remove('hidden');
        statusBanner.style.cursor = (!isSuccess && onClickError) ? 'pointer' : 'default';
        statusBanner.onclick = (!isSuccess && onClickError) ? onClickError : null;
    }

    function handleFile(file) {
        const looksCsv = file.name.toLowerCase().endsWith('.csv')
            || (file.type && (file.type.includes('csv') || file.type.includes('text')));
        if (!looksCsv) {
            showStatus('Please upload a valid .csv file.', false, () => modalApi.showModal(null));
            modalApi.showModal((target) => {
                target.appendChild(el('strong', { text: 'File Type Error: ' }));
                target.appendChild(document.createTextNode(`"${file.name}" is not a CSV file. Please upload a .csv file.`));
            });
            return;
        }
        const reader = new FileReader();
        reader.onload = async (ev) => {
            const engine = new PortfolioCSVEngine();
            const parsed = engine.parse(String(ev.target?.result || ''));
            if (!parsed.success) {
                const openDiag = () => modalApi.showModal((target) => {
                    target.appendChild(el('strong', { text: parsed.error }));
                    target.appendChild(el('br'));
                    if (parsed.detectedHeaders?.length > 0) {
                        target.appendChild(document.createTextNode('Detected columns: '));
                        target.appendChild(el('code', { text: `[${parsed.detectedHeaders.join(', ')}]` }));
                        target.appendChild(el('br'));
                    }
                    target.appendChild(document.createTextNode('Please match a supported broker format below or download the sample template.'));
                });
                showStatus('Format not recognized. Click for guide.', false, openDiag);
                openDiag();
                return;
            }
            showStatus(`Resolving ${parsed.items.length} row(s)...`, true);
            const result = await engine.resolveWithBackend(parsed);
            const dupCount = result.items.filter(i => i.duplicates > 1).length;
            const note = dupCount > 0 ? ` (${dupCount} merged)` : '';
            showStatus(`Detected ${result.parserName}: ${result.items.length} holdings imported${note}.`, true);
            await onParsedSuccess(result);
        };
        reader.onerror = () => {
            showStatus('Failed to read file from disk.', false);
        };
        reader.readAsText(file);
    }
}
