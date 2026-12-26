/**
 * Safe DOM helpers, currency formatters, toast notifications, and AbortController API client.
 * Never uses innerHTML with untrusted data (prevents DOM XSS).
 */

export function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, val] of Object.entries(attrs || {})) {
        if (val === undefined || val === null || val === false) continue;
        if (key === 'className') {
            node.className = val;
        } else if (key === 'text') {
            node.textContent = String(val);
        } else if (key === 'dataset' && typeof val === 'object') {
            for (const [dk, dv] of Object.entries(val)) {
                node.dataset[dk] = String(dv);
            }
        } else if (key === 'style' && typeof val === 'object') {
            Object.assign(node.style, val);
        } else if (key.startsWith('on') && typeof val === 'function') {
            node.addEventListener(key.slice(2).toLowerCase(), val);
        } else if (val === true) {
            node.setAttribute(key, '');
        } else {
            node.setAttribute(key, String(val));
        }
    }
    const list = Array.isArray(children) ? children : [children];
    for (const child of list) {
        if (child === undefined || child === null || child === false) continue;
        if (typeof child === 'string' || typeof child === 'number') {
            node.appendChild(document.createTextNode(String(child)));
        } else {
            node.appendChild(child);
        }
    }
    return node;
}

export function clearNode(node) {
    if (!node) return;
    while (node.firstChild) {
        node.removeChild(node.firstChild);
    }
}

export function formatCurrency(value, currency = 'INR', decimals = 2) {
    const num = Number(value);
    if (!Number.isFinite(num)) return 'N/A';
    const ccy = (currency || 'USD').toUpperCase();
    const locale = ccy === 'INR' ? 'en-IN' : 'en-US';
    return new Intl.NumberFormat(locale, {
        style: 'currency',
        currency: ccy,
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
    }).format(num);
}

export function formatCompactCurrency(value, currency = 'INR') {
    const num = Number(value);
    if (!Number.isFinite(num)) return 'N/A';
    const ccy = (currency || 'USD').toUpperCase();
    const sym = ccy === 'INR' ? '₹' : '$';
    const sign = num < 0 ? '-' : '';
    const abs = Math.abs(num);

    if (ccy === 'INR') {
        if (abs >= 1e7) return `${sign}${sym}${(abs / 1e7).toFixed(2)}Cr`;
        if (abs >= 1e5) return `${sign}${sym}${(abs / 1e5).toFixed(2)}L`;
        if (abs >= 1e3) return `${sign}${sym}${(abs / 1e3).toFixed(1)}k`;
        return `${sign}${sym}${abs.toFixed(0)}`;
    }
    if (abs >= 1e9) return `${sign}${sym}${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}${sym}${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}${sym}${(abs / 1e3).toFixed(1)}k`;
    return `${sign}${sym}${abs.toFixed(0)}`;
}

export function currencySymbol(currency = 'INR') {
    return (currency || 'USD').toUpperCase() === 'INR' ? '₹' : '$';
}

export function showToast(message, type = 'info', durationMs = 4500) {
    let container = document.getElementById('toast-container');
    if (!container) {
        container = el('div', { id: 'toast-container', className: 'toast-container', 'aria-live': 'polite' });
        document.body.appendChild(container);
    }
    const toast = el('div', { className: `toast toast-${type}` }, [
        el('span', { className: 'toast-message', text: message }),
        el('button', {
            type: 'button',
            className: 'toast-close',
            'aria-label': 'Dismiss notification',
            text: '×',
            onclick: () => toast.remove(),
        }),
    ]);
    container.appendChild(toast);
    if (durationMs > 0) {
        setTimeout(() => {
            toast.classList.add('toast-exit');
            setTimeout(() => toast.remove(), 220);
        }, durationMs);
    }
}

export function renderWarningBanner(container, warnings = []) {
    if (!container) return;
    clearNode(container);
    if (!warnings || warnings.length === 0) {
        container.classList.add('hidden');
        return;
    }
    container.classList.remove('hidden');
    container.appendChild(el('strong', { text: 'Notes & Disambiguations:' }));
    const ul = el('ul', { className: 'warning-list' });
    for (const w of warnings) {
        ul.appendChild(el('li', { text: String(w) }));
    }
    container.appendChild(ul);
}

export function downloadBlob(content, filename, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = el('a', { href: url, download: filename });
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    // Revoke after browser triggers download to prevent memory leaks.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const activeControllers = new Map();

export async function apiRequest(key, url, options = {}, timeoutMs = 28000) {
    if (key && activeControllers.has(key)) {
        activeControllers.get(key).abort();
    }
    const controller = new AbortController();
    if (key) activeControllers.set(key, controller);
    const timer = setTimeout(() => controller.abort(new Error('Request timed out')), timeoutMs);

    try {
        const resp = await fetch(url, {
            ...options,
            signal: controller.signal,
            headers: {
                'Content-Type': 'application/json',
                ...(options.headers || {}),
            },
        });
        if (!resp.ok) {
            let msg = `Request failed (${resp.status})`;
            try {
                const payload = await resp.json();
                if (payload && typeof payload.detail === 'object') {
                    const reqId = payload.detail.request_id ? ` [ref: ${payload.detail.request_id}]` : '';
                    msg = `${payload.detail.message || msg}${reqId}`;
                } else if (payload && typeof payload.detail === 'string') {
                    msg = payload.detail;
                } else if (payload && Array.isArray(payload.detail) && payload.detail[0]?.msg) {
                    msg = payload.detail[0].msg;
                }
            } catch (_) {
                const txt = await resp.text().catch(() => '');
                if (txt) msg = txt.slice(0, 200);
            }
            throw new Error(msg);
        }
        return await resp.json();
    } catch (err) {
        if (err && err.name === 'AbortError') {
            const abortErr = new Error('Request cancelled or timed out.');
            abortErr.isAbort = true;
            throw abortErr;
        }
        throw err;
    } finally {
        clearTimeout(timer);
        if (key && activeControllers.get(key) === controller) {
            activeControllers.delete(key);
        }
    }
}

export function renderInlineError(container, message) {
    if (!container) return;
    clearNode(container);
    if (!message) {
        container.classList.add('hidden');
        return;
    }
    container.classList.remove('hidden');
    container.appendChild(el('span', { text: message }));
}

export function safeExternalHref(url) {
    try {
        const u = new URL(url);
        return (u.protocol === 'https:' || u.protocol === 'http:') ? u.toString() : '#';
    } catch (_) {
        return '#';
    }
}
