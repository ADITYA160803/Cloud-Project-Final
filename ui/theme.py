import html
from typing import List, Tuple
import streamlit as st
from config import config
from services.aws_auth_service import aws_auth_service

# Crisp Lucide-style SVG icon paths (24x24 viewBox, 1.65px stroke)
_ICON_PATHS = {
    "cloud": '<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/>',
    "terminal": '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
    "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
    "lock": '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "check": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "x": '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "server": '<rect width="20" height="8" x="2" y="2" rx="2" ry="2"/><rect width="20" height="8" x="2" y="14" rx="2" ry="2"/><line x1="6" x2="6.01" y1="6" y2="6"/><line x1="6" x2="6.01" y1="18" y2="18"/>',
    "network": '<rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/>',
    "layers": '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    "history": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
    "file-code": '<path d="M10 12.5 8 15l2 2.5"/><path d="m14 12.5 2 2.5-2 2.5"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "key": '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
    "activity": '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
}


def icon(name: str, size: int = 16, color: str = "currentColor", cls: str = "") -> str:
    """Returns a clean inline Lucide-style SVG icon."""
    paths = _ICON_PATHS.get(name, _ICON_PATHS["info"])
    class_attr = f' class="{cls}"' if cls else ""
    return (
        f'<svg{class_attr} width="{size}" height="{size}" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.65" stroke-linecap="round" '
        f'stroke-linejoin="round" style="flex-shrink:0; display:inline-block; vertical-align:-0.16em;">'
        f'{paths}</svg>'
    )


def status_dot(tone: str = "neutral") -> str:
    """Returns a crisp status indicator dot."""
    tone_map = {
        "positive": "var(--status-positive)",
        "warning": "var(--status-warning)",
        "negative": "var(--status-negative)",
        "accent": "var(--accent)",
        "secondary": "var(--accent-secondary)",
        "neutral": "var(--text-muted)",
    }
    color = tone_map.get(tone, "var(--text-muted)")
    return (
        f'<span class="cc-dot" style="display:inline-block; width:7px; height:7px; '
        f'border-radius:9999px; background:{color}; box-shadow:0 0 0 2px var(--glass-bg); '
        f'flex-shrink:0;"></span>'
    )


def render_stepper(steps: List[Tuple[str, str]]):
    """Renders a unified 5-stage horizontal Midnight Aurora glass stepper.

    Each item in `steps` is `(label, state)` where state is `'done' | 'active' | 'pending' | 'error'`.
    """
    items_html = []
    for idx, (label, state) in enumerate(steps, start=1):
        if state == "done":
            num_color = "var(--status-positive)"
            text_col = "var(--text-primary)"
            badge = "Done"
            ring = "var(--status-positive-soft)"
        elif state == "active":
            num_color = "var(--accent)"
            text_col = "var(--text-primary)"
            badge = "Active"
            ring = "var(--accent-soft)"
        elif state == "error":
            num_color = "var(--status-negative)"
            text_col = "var(--status-negative)"
            badge = "Attention"
            ring = "var(--status-negative-soft)"
        else:
            num_color = "var(--text-muted)"
            text_col = "var(--text-muted)"
            badge = "Pending"
            ring = "var(--glass-subtle)"

        items_html.append(
            f'<div class="cc-step cc-step-{state}">'
            f'<div class="cc-step-top">'
            f'<span class="cc-step-num" style="background:{ring}; color:{num_color};">{idx}</span>'
            f'<span class="cc-step-state" style="color:{num_color};">{badge}</span>'
            f'</div>'
            f'<div class="cc-step-label" style="color:{text_col};">{html.escape(label)}</div>'
            f'</div>'
        )
    st.markdown(f'<div class="cc-stepper">{"".join(items_html)}</div>', unsafe_allow_html=True)


_FONT_IMPORT = "@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&display=swap');"

_SHARED_STRUCTURE_CSS = """
:root {
    --font-sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --ease-out: cubic-bezier(0.22, 1, 0.36, 1);
    --radius-sm: 6px;
    --radius-md: 10px;
    --radius-lg: 14px;
    --radius-xl: 16px;
}

html, body, .stApp, [data-testid="stAppViewContainer"] {
    font-family: var(--font-sans) !important;
    font-feature-settings: "cv02", "cv03", "cv04", "cv11";
    -webkit-font-smoothing: antialiased;
    background-color: var(--bg-primary) !important;
    background-image: var(--bg-ambient) !important;
    background-attachment: fixed !important;
    background-repeat: no-repeat !important;
    background-size: cover !important;
    color: var(--text-primary) !important;
    transition: background-color 220ms var(--ease-out), color 220ms var(--ease-out);
}

/* Make inner Streamlit layout wrappers transparent so Midnight Aurora background shows through */
[data-testid="stMain"],
[data-testid="stAppViewBlockContainer"],
[data-testid="stMainBlockContainer"],
header[data-testid="stHeader"],
[data-testid="stToolbar"],
[data-testid="stBottom"],
[data-testid="stBottom"] > div {
    background: transparent !important;
    background-color: transparent !important;
}

header[data-testid="stHeader"] {
    backdrop-filter: none !important;
    -webkit-backdrop-filter: none !important;
    z-index: 999 !important;
}

.block-container,
[data-testid="stMainBlockContainer"] {
    padding-top: 4.5rem !important;
    padding-bottom: 3rem !important;
    padding-left: 2rem !important;
    padding-right: 2rem !important;
    max-width: 1320px !important;
}

/* Typography */
h1, h2, h3, h4, h5, h6 {
    font-family: var(--font-sans) !important;
    color: var(--text-primary) !important;
    font-weight: 600 !important;
    letter-spacing: -0.015em;
}
p, span, label, li, .stMarkdown {
    color: var(--text-secondary);
}
code, pre, .cc-mono, div[data-testid="stCodeBlock"] pre {
    font-family: var(--font-mono) !important;
    font-size: 0.85em;
}
div[data-testid="stMetricValue"], .cc-tabular {
    font-variant-numeric: tabular-nums !important;
}

/* Frosted Glass Sidebar */
section[data-testid="stSidebar"],
section[data-testid="stSidebar"] > div:first-child {
    background: var(--glass-sidebar) !important;
    background-color: var(--glass-sidebar) !important;
    backdrop-filter: blur(24px) saturate(150%) !important;
    -webkit-backdrop-filter: blur(24px) saturate(150%) !important;
    border-right: 1px solid var(--glass-border) !important;
}
section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] span {
    color: var(--text-secondary);
}

/* Sidebar Brand */
.cc-brand {
    padding: 8px 4px 16px 4px;
    border-bottom: 1px solid var(--glass-border);
    margin-bottom: 16px;
}
.cc-brand-row {
    display: flex;
    align-items: center;
    gap: 10px;
}
.cc-brand-mark {
    width: 32px;
    height: 32px;
    border-radius: 9px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: var(--accent-soft);
    border: 1px solid var(--accent-soft-border);
    color: var(--accent);
    box-shadow: var(--glass-highlight);
}
.cc-brand-name {
    font-size: 16px;
    font-weight: 600;
    color: var(--text-primary) !important;
    letter-spacing: -0.02em;
}
.cc-brand-ver {
    font-family: var(--font-mono);
    font-size: 11px;
    font-weight: 600;
    color: var(--accent) !important;
    background: var(--accent-soft);
    border: 1px solid var(--accent-soft-border);
    padding: 1px 6px;
    border-radius: 5px;
}
.cc-brand-sub {
    font-size: 12px;
    color: var(--text-muted) !important;
    margin-top: 6px;
}

/* Sidebar Navigation Pills */
section[data-testid="stSidebar"] div[role="radiogroup"] {
    gap: 4px;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label {
    padding: 8px 12px !important;
    border-radius: var(--radius-md) !important;
    border: 1px solid transparent !important;
    transition: background-color 160ms var(--ease-out), border-color 160ms var(--ease-out), color 160ms var(--ease-out) !important;
    margin: 0 !important;
    min-height: 38px;
    display: flex !important;
    align-items: center !important;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label > div:first-child {
    display: none !important;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label p {
    font-size: 14px !important;
    font-weight: 500 !important;
    color: var(--text-secondary) !important;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:hover {
    background: var(--glass-raised) !important;
    border-color: var(--glass-border) !important;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) {
    background: var(--glass-raised) !important;
    border-color: var(--accent-soft-border) !important;
    box-shadow: var(--glass-highlight) !important;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) p {
    color: var(--accent) !important;
    font-weight: 600 !important;
}

/* Sidebar Section Labels & Guardrail Rows */
.cc-sidebar-label {
    font-size: 12px;
    font-weight: 600;
    color: var(--text-muted) !important;
    margin: 8px 0 8px 2px;
}
.cc-guardrail-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 12px;
    margin-bottom: 6px;
    border-radius: var(--radius-md);
    background: var(--glass-subtle);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    border: 1px solid var(--glass-border);
    font-size: 13px;
    color: var(--text-secondary);
}
.cc-guardrail-left {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--text-primary);
    font-weight: 500;
}
.cc-guardrail-meta {
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--text-muted);
}

/* Top Header */
.cc-page-title {
    font-size: 26px !important;
    font-weight: 600 !important;
    letter-spacing: -0.02em;
    color: var(--text-primary) !important;
    margin: 0 !important;
    padding-top: 2px !important;
    line-height: 1.25 !important;
}
.cc-status-pill {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 7px 14px;
    border-radius: var(--radius-md);
    background: var(--glass-bg);
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
    border: 1px solid var(--glass-border-strong);
    font-size: 12px;
    font-family: var(--font-mono);
    color: var(--text-primary);
    box-shadow: var(--glass-shadow), var(--glass-highlight);
}

/* Single Clickable Quick-Start Template Cards */
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] button {
    background: var(--glass-bg) !important;
    background-color: var(--glass-bg) !important;
    backdrop-filter: blur(18px) saturate(150%) !important;
    -webkit-backdrop-filter: blur(18px) saturate(150%) !important;
    border: 1px solid var(--glass-border) !important;
    border-radius: var(--radius-lg) !important;
    padding: 16px 18px !important;
    min-height: 92px !important;
    height: auto !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: flex-start !important;
    justify-content: flex-start !important;
    text-align: left !important;
    box-shadow: var(--glass-shadow), var(--glass-highlight) !important;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] button > div {
    width: 100% !important;
    text-align: left !important;
    align-items: flex-start !important;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] button p {
    text-align: left !important;
    color: var(--text-secondary) !important;
    font-size: 12.5px !important;
    font-weight: 400 !important;
    line-height: 1.45 !important;
    margin: 0 !important;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] button p:first-child {
    color: var(--text-primary) !important;
    font-size: 14px !important;
    font-weight: 600 !important;
    margin-bottom: 6px !important;
    padding-left: 22px !important;
    position: relative !important;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(1) button p:first-child::before,
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(2) button p:first-child::before,
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(3) button p:first-child::before {
    content: "";
    position: absolute;
    left: 0;
    top: 2px;
    width: 15px;
    height: 15px;
    background-color: var(--accent);
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(1) button p:first-child::before {
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect width='18' height='11' x='3' y='11' rx='2' ry='2'/%3E%3Cpath d='M7 11V7a5 5 0 0 1 10 0v4'/%3E%3C/svg%3E") no-repeat center / contain;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect width='18' height='11' x='3' y='11' rx='2' ry='2'/%3E%3Cpath d='M7 11V7a5 5 0 0 1 10 0v4'/%3E%3C/svg%3E") no-repeat center / contain;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(2) button p:first-child::before {
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Ccircle cx='12' cy='12' r='10'/%3E%3Cpath d='M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20'/%3E%3Cpath d='M2 12h20'/%3E%3C/svg%3E") no-repeat center / contain;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Ccircle cx='12' cy='12' r='10'/%3E%3Cpath d='M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20'/%3E%3Cpath d='M2 12h20'/%3E%3C/svg%3E") no-repeat center / contain;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] [data-testid="stColumn"]:nth-child(3) button p:first-child::before {
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z'/%3E%3C/svg%3E") no-repeat center / contain;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z'/%3E%3C/svg%3E") no-repeat center / contain;
}
div[data-testid="stElementContainer"]:has(#cc-templates-anchor) + div[data-testid="stHorizontalBlock"] button:hover:not(:disabled) {
    background: var(--glass-raised) !important;
    background-color: var(--glass-raised) !important;
    border-color: var(--accent-soft-border) !important;
    transform: translateY(-2px) !important;
}

/* Frosted Glass Cards */
div.cloud-card, .cc-glass-card {
    background: var(--glass-bg);
    backdrop-filter: blur(20px) saturate(150%);
    -webkit-backdrop-filter: blur(20px) saturate(150%);
    border: 1px solid var(--glass-border);
    border-radius: var(--radius-lg);
    padding: 20px 24px;
    margin-bottom: 16px;
    box-shadow: var(--glass-shadow), var(--glass-highlight);
    color: var(--text-primary);
    transition: border-color 180ms var(--ease-out), transform 180ms var(--ease-out), background-color 180ms var(--ease-out);
}
div.cloud-card:hover, .cc-glass-card:hover {
    border-color: var(--glass-border-strong);
    transform: translateY(-1px);
}

/* Higher-opacity operational card for critical warnings, diffs & verification */
.cc-glass-solid {
    background: var(--glass-solid);
    backdrop-filter: blur(20px) saturate(140%);
    -webkit-backdrop-filter: blur(20px) saturate(140%);
    border: 1px solid var(--glass-border-strong);
    border-radius: var(--radius-lg);
    padding: 20px 24px;
    margin-bottom: 16px;
    box-shadow: var(--glass-shadow), var(--glass-highlight);
    color: var(--text-primary);
}

/* Quick-start Template Cards */
.cc-template-card {
    background: var(--glass-bg);
    backdrop-filter: blur(18px) saturate(150%);
    -webkit-backdrop-filter: blur(18px) saturate(150%);
    border: 1px solid var(--glass-border);
    border-radius: var(--radius-lg);
    padding: 16px 18px;
    margin-bottom: 10px;
    box-shadow: var(--glass-shadow), var(--glass-highlight);
    transition: border-color 180ms var(--ease-out), transform 180ms var(--ease-out), background-color 180ms var(--ease-out);
}
.cc-template-card:hover {
    background: var(--glass-raised);
    border-color: var(--accent-soft-border);
    transform: translateY(-2px);
}
.cc-template-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 14px;
    font-weight: 600;
    color: var(--text-primary);
    margin-bottom: 6px;
}
.cc-template-desc {
    font-size: 12.5px;
    color: var(--text-secondary);
    line-height: 1.45;
}

/* Card Internal Grid & Badges */
.cc-card-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 15px;
    font-weight: 600;
    color: var(--text-primary) !important;
    margin-bottom: 16px;
}
.cc-card-title-left {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--text-primary) !important;
}
.cc-kv-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 16px;
}
.cc-kv-label {
    font-size: 12px;
    color: var(--text-muted) !important;
    margin-bottom: 4px;
}
.cc-kv-val {
    font-size: 13.5px;
    font-weight: 500;
    color: var(--text-primary) !important;
    word-break: break-word;
}
.cc-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 10px;
    border-radius: var(--radius-sm);
    font-size: 12px;
    font-weight: 500;
    font-family: var(--font-mono);
    border: 1px solid var(--glass-border);
    background: var(--glass-raised);
    color: var(--text-primary);
}
.cc-badge-positive {
    color: var(--status-positive);
    border-color: var(--status-positive-border);
    background: var(--status-positive-soft);
}
.cc-badge-warning {
    color: var(--status-warning);
    border-color: var(--status-warning-border);
    background: var(--status-warning-soft);
}
.cc-badge-negative {
    color: var(--status-negative);
    border-color: var(--status-negative-border);
    background: var(--status-negative-soft);
}
.cc-badge-accent {
    color: var(--accent);
    border-color: var(--accent-soft-border);
    background: var(--accent-soft);
}

/* Unified 5-Stage Stepper */
.cc-stepper {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px;
    margin-bottom: 22px;
}
@media (max-width: 768px) {
    .cc-stepper {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
.cc-step {
    background: var(--glass-bg);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border: 1px solid var(--glass-border);
    border-radius: var(--radius-md);
    padding: 12px 14px;
    box-shadow: var(--glass-shadow), var(--glass-highlight);
}
.cc-step-active {
    background: var(--glass-raised);
    border-color: var(--accent-soft-border);
}
.cc-step-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 6px;
}
.cc-step-num {
    width: 22px;
    height: 22px;
    border-radius: 6px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-family: var(--font-mono);
    font-size: 11px;
    font-weight: 600;
}
.cc-step-state {
    font-family: var(--font-mono);
    font-size: 11px;
}
.cc-step-label {
    font-size: 13px;
    font-weight: 500;
}

/* Chat Bubbles & Composer */
div.chat-user {
    background: var(--glass-raised);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 1px solid var(--accent-soft-border);
    border-radius: var(--radius-lg);
    padding: 14px 18px;
    margin-bottom: 10px;
    color: var(--text-primary);
    box-shadow: var(--glass-shadow), var(--glass-highlight);
}
div.chat-ai {
    background: var(--glass-bg);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 1px solid var(--glass-border);
    border-radius: var(--radius-lg);
    padding: 14px 18px;
    margin-bottom: 10px;
    color: var(--text-primary);
    box-shadow: var(--glass-shadow), var(--glass-highlight);
}
.cc-chat-meta {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-muted);
    margin-bottom: 6px;
}

/* Composer Form Glass Shell */
div[data-testid="stForm"] {
    background: var(--glass-bg) !important;
    backdrop-filter: blur(22px) saturate(150%) !important;
    -webkit-backdrop-filter: blur(22px) saturate(150%) !important;
    border: 1px solid var(--glass-border-strong) !important;
    border-radius: var(--radius-xl) !important;
    padding: 20px 22px !important;
    box-shadow: var(--glass-shadow), var(--glass-highlight) !important;
}

/* Inputs, Text Areas & Placeholders (Strict Dark & Light Readability) */
[data-testid="stWidgetLabel"] p,
[data-testid="stWidgetLabel"] label,
.stRadio label p,
.stCheckbox label p {
    color: var(--text-secondary) !important;
}
div[data-baseweb="base-input"],
div[data-baseweb="textarea"],
div[data-baseweb="input"] {
    background-color: var(--input-bg) !important;
    border: 1px solid var(--input-border) !important;
    border-radius: var(--radius-md) !important;
    transition: border-color 160ms var(--ease-out), box-shadow 160ms var(--ease-out) !important;
}
div[data-baseweb="textarea"] textarea,
div[data-baseweb="input"] input,
div[data-testid="stTextInput"] input,
div[data-testid="stTextArea"] textarea {
    background-color: transparent !important;
    color: var(--input-text) !important;
    -webkit-text-fill-color: var(--input-text) !important;
    caret-color: var(--accent) !important;
}
div[data-baseweb="textarea"] textarea::placeholder,
div[data-baseweb="input"] input::placeholder,
div[data-testid="stTextInput"] input::placeholder,
div[data-testid="stTextArea"] textarea::placeholder {
    color: var(--text-muted) !important;
    -webkit-text-fill-color: var(--text-muted) !important;
    opacity: 1 !important;
}
div[data-baseweb="base-input"]:focus-within,
div[data-baseweb="textarea"]:focus-within {
    border-color: var(--accent) !important;
    box-shadow: 0 0 0 2px var(--accent-soft) !important;
}

/* Selectboxes & Dropdowns */
div[data-baseweb="select"] > div {
    background-color: var(--input-bg) !important;
    color: var(--input-text) !important;
    border: 1px solid var(--input-border) !important;
    border-radius: var(--radius-md) !important;
}
div[data-baseweb="select"] span,
div[data-baseweb="select"] div,
div[data-baseweb="select"] svg {
    color: var(--input-text) !important;
    fill: var(--input-text) !important;
}
div[data-baseweb="popover"],
div[data-baseweb="menu"],
ul[role="listbox"] {
    background: var(--glass-solid) !important;
    backdrop-filter: blur(20px) !important;
    -webkit-backdrop-filter: blur(20px) !important;
    color: var(--text-primary) !important;
    border: 1px solid var(--glass-border-strong) !important;
    border-radius: var(--radius-md) !important;
}
li[role="option"] {
    background: transparent !important;
    color: var(--text-primary) !important;
}
li[role="option"]:hover {
    background: var(--glass-raised) !important;
}

/* Native Streamlit Alerts (Info, Warning, Error, Success) */
[data-testid="stAlertContainer"],
div[data-testid="stAlert"] {
    background: var(--glass-solid) !important;
    backdrop-filter: blur(16px) !important;
    -webkit-backdrop-filter: blur(16px) !important;
    border: 1px solid var(--glass-border-strong) !important;
    border-radius: var(--radius-md) !important;
    color: var(--text-primary) !important;
}
[data-testid="stAlertContainer"] p,
[data-testid="stAlertContainer"] li,
[data-testid="stAlertContainer"] strong,
div[data-testid="stAlert"] p,
div[data-testid="stAlert"] li,
div[data-testid="stAlert"] strong {
    color: var(--text-primary) !important;
}

/* Expanders */
details[data-testid="stExpander"],
div[data-testid="stExpander"] {
    background: var(--glass-bg) !important;
    backdrop-filter: blur(16px) !important;
    -webkit-backdrop-filter: blur(16px) !important;
    border: 1px solid var(--glass-border) !important;
    border-radius: var(--radius-lg) !important;
    color: var(--text-primary) !important;
}
details[data-testid="stExpander"] summary,
div[data-testid="stExpander"] summary p {
    color: var(--text-primary) !important;
    font-weight: 500 !important;
}
details[data-testid="stExpander"] div[data-testid="stExpanderDetails"] {
    background: transparent !important;
    color: var(--text-primary) !important;
}

/* Code Blocks, Inline Code & Tables */
code, pre, div[data-testid="stCodeBlock"], div[data-testid="stCodeBlock"] > div {
    background-color: var(--code-bg) !important;
    color: var(--code-text) !important;
    border-color: var(--glass-border) !important;
    border-radius: var(--radius-md) !important;
}
[data-testid="stMarkdownContainer"] code {
    padding: 2px 6px !important;
    border: 1px solid var(--glass-border) !important;
    border-radius: 5px !important;
}
[data-testid="stCaptionContainer"] p {
    color: var(--text-muted) !important;
}
div[data-testid="stDataFrame"], div[data-testid="stTable"] {
    background: var(--glass-solid) !important;
    border: 1px solid var(--glass-border-strong) !important;
    border-radius: var(--radius-lg) !important;
    box-shadow: var(--glass-shadow) !important;
    overflow: hidden;
}
div[data-testid="stDataFrame"] [data-testid="stElementToolbar"] {
    background: var(--glass-solid) !important;
    border: 1px solid var(--glass-border) !important;
    color: var(--text-primary) !important;
}
div[data-testid="stTable"] thead tr th {
    background: var(--table-header-bg) !important;
    color: var(--text-primary) !important;
    border-color: var(--glass-border) !important;
    font-weight: 600 !important;
}
div[data-testid="stTable"] tbody tr td {
    background: var(--table-row-bg) !important;
    color: var(--text-primary) !important;
    border-color: var(--glass-border) !important;
}
div[data-testid="stTable"] tbody tr:hover td {
    background: var(--table-row-hover) !important;
}

/* Deployment History Theme-Native Table */
.cc-table-wrap {
    width: 100%;
    max-height: 400px;
    overflow-x: auto;
    overflow-y: auto;
    background: var(--table-row-bg);
    border: 1px solid var(--glass-border-strong);
    border-radius: var(--radius-lg);
    box-shadow: var(--glass-shadow);
    margin-bottom: 16px;
}
table.cc-history-table {
    width: 100%;
    border-collapse: collapse;
    font-family: var(--font-sans);
    font-size: 13.5px;
    text-align: left;
}
table.cc-history-table thead th {
    position: sticky;
    top: 0;
    z-index: 2;
    background: var(--table-header-bg);
    color: var(--text-primary);
    font-weight: 600;
    font-size: 12.5px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--glass-border-strong);
    white-space: nowrap;
}
table.cc-history-table tbody td {
    background: var(--table-row-bg);
    color: var(--text-primary);
    padding: 11px 16px;
    border-bottom: 1px solid var(--glass-border);
    vertical-align: middle;
}
table.cc-history-table tbody tr:last-child td {
    border-bottom: none;
}
table.cc-history-table tbody tr:hover td {
    background: var(--table-row-hover);
}
table.cc-history-table tbody tr.cc-row-selected td {
    background: var(--accent-soft);
}
table.cc-history-table tbody tr.cc-row-selected td:first-child {
    box-shadow: inset 3px 0 0 var(--accent);
}
table.cc-history-table td.cc-mono-cell {
    font-family: var(--font-mono);
    font-size: 12.5px;
}

/* Metrics */
div[data-testid="stMetricValue"] {
    color: var(--text-primary) !important;
    font-weight: 600 !important;
    font-size: 1.75rem !important;
}
div[data-testid="stMetricLabel"] {
    color: var(--text-muted) !important;
    font-size: 12px !important;
}

/* Buttons (Streamlit 1.54.0 + Legacy Selectors) */
button[kind="primary"],
button[kind="secondary"],
button[data-testid="stBaseButton-primary"],
button[data-testid="stBaseButton-secondary"],
button[data-testid="stBaseButton-primaryFormSubmit"],
button[data-testid="baseButton-primary"],
button[data-testid="baseButton-secondary"],
div[data-testid="stFormSubmitButton"] button {
    position: relative !important;
    border-radius: var(--radius-md) !important;
    font-weight: 600 !important;
    font-size: 13.5px !important;
    min-height: 40px !important;
    padding: 8px 18px !important;
    transition: background-color 180ms var(--ease-out), border-color 180ms var(--ease-out), transform 150ms var(--ease-out), box-shadow 180ms var(--ease-out) !important;
}

button[kind="primary"],
button[data-testid="stBaseButton-primary"],
button[data-testid="stBaseButton-primaryFormSubmit"],
button[data-testid="baseButton-primary"],
div[data-testid="stFormSubmitButton"] button {
    background: var(--btn-primary-bg) !important;
    background-color: var(--btn-primary-bg) !important;
    color: var(--btn-primary-text) !important;
    border: 1px solid var(--btn-primary-border) !important;
    box-shadow: var(--glass-highlight) !important;
}
button[kind="primary"] p,
button[data-testid="stBaseButton-primary"] p,
button[data-testid="stBaseButton-primaryFormSubmit"] p,
button[data-testid="baseButton-primary"] p,
div[data-testid="stFormSubmitButton"] button p {
    color: var(--btn-primary-text) !important;
    font-weight: 600 !important;
}
button[kind="primary"]:hover:not(:disabled),
button[data-testid="stBaseButton-primary"]:hover:not(:disabled),
button[data-testid="stBaseButton-primaryFormSubmit"]:hover:not(:disabled),
button[data-testid="baseButton-primary"]:hover:not(:disabled),
div[data-testid="stFormSubmitButton"] button:hover:not(:disabled) {
    background: var(--btn-primary-hover) !important;
    background-color: var(--btn-primary-hover) !important;
    transform: translateY(-1px);
}
button[kind="primary"]:active:not(:disabled),
button[data-testid="stBaseButton-primary"]:active:not(:disabled),
div[data-testid="stFormSubmitButton"] button:active:not(:disabled) {
    transform: scale(0.985);
}

button[kind="secondary"],
button[data-testid="stBaseButton-secondary"],
button[data-testid="baseButton-secondary"] {
    background: var(--btn-secondary-bg) !important;
    background-color: var(--btn-secondary-bg) !important;
    color: var(--btn-secondary-text) !important;
    border: 1px solid var(--glass-border-strong) !important;
    box-shadow: var(--glass-highlight) !important;
}
button[kind="secondary"] p,
button[data-testid="stBaseButton-secondary"] p,
button[data-testid="baseButton-secondary"] p {
    color: var(--btn-secondary-text) !important;
    font-weight: 500 !important;
}
button[kind="secondary"]:hover:not(:disabled),
button[data-testid="stBaseButton-secondary"]:hover:not(:disabled),
button[data-testid="baseButton-secondary"]:hover:not(:disabled) {
    background: var(--btn-secondary-hover) !important;
    background-color: var(--btn-secondary-hover) !important;
    border-color: var(--accent-soft-border) !important;
    transform: translateY(-1px);
}
button:focus-visible {
    outline: 2px solid var(--accent-secondary) !important;
    outline-offset: 2px !important;
}
button:disabled {
    opacity: 0.5 !important;
    cursor: not-allowed !important;
}

/* Animated Paper-Plane Send Icon on Chat Form Submit */
@keyframes ccPlaneCruise {
    0%   { transform: translate(0, 0) rotate(0deg); opacity: 0.92; }
    45%  { transform: translate(3px, -2px) rotate(-4deg); opacity: 1; }
    65%  { transform: translate(8px, -6px) rotate(-8deg); opacity: 0.15; }
    66%  { transform: translate(-6px, 4px) rotate(4deg); opacity: 0.0; }
    100% { transform: translate(0, 0) rotate(0deg); opacity: 0.92; }
}
@keyframes ccPlaneLaunch {
    0%   { transform: translate(0, 0) rotate(0deg); opacity: 1; }
    55%  { transform: translate(11px, -8px) rotate(-10deg); opacity: 0.12; }
    56%  { transform: translate(-8px, 6px) rotate(6deg); opacity: 0; }
    100% { transform: translate(0, 0) rotate(0deg); opacity: 1; }
}
div[data-testid="stFormSubmitButton"] button {
    padding-right: 40px !important;
}
div[data-testid="stFormSubmitButton"] button::before {
    content: "";
    position: absolute;
    right: 14px;
    top: 50%;
    width: 15px;
    height: 15px;
    margin-top: -7.5px;
    background-color: currentColor;
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z'/%3E%3Cpath d='m21.854 2.147-10.94 10.939'/%3E%3C/svg%3E") no-repeat center / contain;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z'/%3E%3Cpath d='m21.854 2.147-10.94 10.939'/%3E%3C/svg%3E") no-repeat center / contain;
    animation: ccPlaneCruise 3.4s var(--ease-out) infinite;
    pointer-events: none;
}
div[data-testid="stFormSubmitButton"] button:hover:not(:disabled)::before,
div[data-testid="stFormSubmitButton"] button:focus-visible:not(:disabled)::before {
    animation: ccPlaneLaunch 1.15s var(--ease-out) infinite;
}
div[data-testid="stFormSubmitButton"] button:disabled::before {
    animation: none;
    opacity: 0.4;
}

/* Tabs */
button[data-baseweb="tab"] {
    font-family: var(--font-mono) !important;
    font-size: 13px !important;
    color: var(--text-secondary) !important;
}
button[data-baseweb="tab"][aria-selected="true"] {
    color: var(--accent) !important;
}

/* Reduced Motion & Fallback for backdrop-filter */
@media (prefers-reduced-motion: reduce) {
    div[data-testid="stFormSubmitButton"] button::before {
        animation: none !important;
    }
    div.cloud-card,
    .cc-glass-card,
    .cc-template-card,
    button {
        transition: none !important;
    }
}

@supports not ((backdrop-filter: blur(12px)) or (-webkit-backdrop-filter: blur(12px))) {
    div.cloud-card, .cc-glass-card, .cc-template-card, section[data-testid="stSidebar"], div[data-testid="stForm"] {
        background: var(--glass-solid) !important;
    }
}
"""

DARK_THEME_CSS = f"""
<style>
{_FONT_IMPORT}
:root {{
    --bg-primary: #0B1220;
    --bg-secondary: #101B2B;
    --bg-ambient: radial-gradient(ellipse 60% 45% at 15% 8%, rgba(45, 212, 191, 0.18), transparent 65%),
                  radial-gradient(ellipse 50% 40% at 86% 18%, rgba(56, 189, 248, 0.14), transparent 65%),
                  radial-gradient(ellipse 70% 45% at 52% 95%, rgba(20, 184, 166, 0.12), transparent 65%);
    --glass-sidebar: rgba(16, 27, 43, 0.78);
    --glass-bg: rgba(20, 35, 55, 0.64);
    --glass-raised: rgba(25, 48, 68, 0.74);
    --glass-subtle: rgba(16, 27, 43, 0.58);
    --glass-solid: rgba(20, 35, 55, 0.94);
    --glass-border: rgba(56, 189, 248, 0.18);
    --glass-border-strong: rgba(45, 212, 191, 0.30);
    --glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.08);
    --glass-shadow: 0 12px 32px rgba(4, 10, 22, 0.42);
    --text-primary: #F1F5F9;
    --text-secondary: #CBD5E1;
    --text-muted: #94A3B8;
    --input-bg: rgba(11, 18, 32, 0.84);
    --input-text: #F1F5F9;
    --input-border: rgba(56, 189, 248, 0.24);
    --code-bg: #08101C;
    --code-text: #E2E8F0;
    --accent: #2DD4BF;
    --accent-secondary: #38BDF8;
    --accent-soft: rgba(45, 212, 191, 0.15);
    --accent-soft-border: rgba(45, 212, 191, 0.36);
    --btn-primary-bg: #2DD4BF;
    --btn-primary-hover: #5EEAD4;
    --btn-primary-text: #06151A;
    --btn-primary-border: rgba(45, 212, 191, 0.7);
    --btn-secondary-bg: rgba(25, 48, 68, 0.76);
    --btn-secondary-hover: rgba(31, 60, 84, 0.92);
    --btn-secondary-text: #F1F5F9;
    --status-positive: #34D399;
    --status-positive-soft: rgba(52, 211, 153, 0.14);
    --status-positive-border: rgba(52, 211, 153, 0.34);
    --status-warning: #FBBF24;
    --status-warning-soft: rgba(251, 191, 36, 0.14);
    --status-warning-border: rgba(251, 191, 36, 0.34);
    --status-negative: #F87171;
    --status-negative-soft: rgba(248, 113, 113, 0.14);
    --status-negative-border: rgba(248, 113, 113, 0.34);
    --table-header-bg: #193044;
    --table-row-bg: #142337;
    --table-row-hover: rgba(45, 212, 191, 0.10);
}}
{_SHARED_STRUCTURE_CSS}
</style>
"""

LIGHT_THEME_CSS = f"""
<style>
{_FONT_IMPORT}
:root {{
    --bg-primary: #F1F7FB;
    --bg-secondary: #E8F1F7;
    --bg-ambient: radial-gradient(ellipse 62% 45% at 12% 6%, rgba(15, 143, 131, 0.13), transparent 65%),
                  radial-gradient(ellipse 55% 42% at 88% 15%, rgba(49, 133, 216, 0.14), transparent 65%),
                  radial-gradient(ellipse 65% 45% at 35% 95%, rgba(56, 189, 248, 0.11), transparent 65%);
    --glass-sidebar: rgba(232, 241, 247, 0.80);
    --glass-bg: rgba(255, 255, 255, 0.72);
    --glass-raised: rgba(232, 244, 247, 0.84);
    --glass-subtle: rgba(232, 241, 247, 0.68);
    --glass-solid: rgba(255, 255, 255, 0.96);
    --glass-border: rgba(49, 133, 216, 0.20);
    --glass-border-strong: rgba(15, 143, 131, 0.28);
    --glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.95);
    --glass-shadow: 0 10px 28px rgba(15, 45, 80, 0.07);
    --text-primary: #0B1220;
    --text-secondary: #334155;
    --text-muted: #52637A;
    --input-bg: rgba(255, 255, 255, 0.92);
    --input-text: #0B1220;
    --input-border: rgba(49, 133, 216, 0.28);
    --code-bg: #E8F4F7;
    --code-text: #0B1220;
    --accent: #0F8F83;
    --accent-secondary: #3185D8;
    --accent-soft: rgba(15, 143, 131, 0.12);
    --accent-soft-border: rgba(15, 143, 131, 0.32);
    --btn-primary-bg: #0F8F83;
    --btn-primary-hover: #0B7A70;
    --btn-primary-text: #FFFFFF;
    --btn-primary-border: #0F8F83;
    --btn-secondary-bg: rgba(255, 255, 255, 0.88);
    --btn-secondary-hover: #E8F4F7;
    --btn-secondary-text: #0B1220;
    --status-positive: #0F8F83;
    --status-positive-soft: rgba(15, 143, 131, 0.12);
    --status-positive-border: rgba(15, 143, 131, 0.30);
    --status-warning: #B45309;
    --status-warning-soft: rgba(217, 119, 6, 0.12);
    --status-warning-border: rgba(217, 119, 6, 0.30);
    --status-negative: #DC2626;
    --status-negative-soft: rgba(220, 38, 38, 0.11);
    --status-negative-border: rgba(220, 38, 38, 0.28);
    --table-header-bg: #E8F1F7;
    --table-row-bg: #FFFFFF;
    --table-row-hover: rgba(15, 143, 131, 0.08);
}}
{_SHARED_STRUCTURE_CSS}
</style>
"""


def apply_theme():
    """Applies the user-selected theme (Dark or Light) globally across the entire app."""
    if "theme" not in st.session_state:
        st.session_state["theme"] = "dark"

    current = st.session_state["theme"]
    css_payload = LIGHT_THEME_CSS if current == "light" else DARK_THEME_CSS

    if hasattr(st, "html"):
        st.html(css_payload)
    else:
        st.markdown(css_payload, unsafe_allow_html=True)


def get_effective_region() -> str:
    """Returns the effective active deployment region from session state or the single source of truth."""
    try:
        import streamlit as st
        if hasattr(st, "session_state"):
            if "active_plan_result" in st.session_state and st.session_state["active_plan_result"]:
                plan = st.session_state["active_plan_result"]
                if getattr(plan, "normalized_spec", None) and getattr(plan.normalized_spec, "region", None):
                    return plan.normalized_spec.region
            if "active_interpreted_infra" in st.session_state and st.session_state["active_interpreted_infra"]:
                infra = st.session_state["active_interpreted_infra"]
                if getattr(infra, "region", None):
                    return infra.region
    except Exception:
        pass

    from services.region_service import get_selected_region
    return get_selected_region()


def render_top_header(page_title: str):
    """Renders the standard top header with real AWS status, effective region, and theme toggle."""
    hcol1, hcol2, hcol3 = st.columns([3, 2.2, 0.9], vertical_alignment="center")

    with hcol1:
        st.markdown(f'<h2 class="cc-page-title">{html.escape(page_title)}</h2>', unsafe_allow_html=True)

    with hcol2:
        active_identity = aws_auth_service.get_active_identity()
        effective_reg = get_effective_region()
        if not config.enable_mock_mode and active_identity and active_identity.is_valid:
            pill_html = (
                f'<span class="cc-status-pill">{status_dot("positive")}'
                f'<span>AWS {html.escape(str(active_identity.account_id))} · {html.escape(effective_reg)}</span></span>'
            )
        elif config.enable_mock_mode:
            pill_html = (
                f'<span class="cc-status-pill">{status_dot("secondary")}'
                f'<span>Mock Mode · {html.escape(effective_reg)}</span></span>'
            )
        else:
            pill_html = (
                f'<span class="cc-status-pill">{status_dot("warning")}'
                f'<span>AWS Disconnected · {html.escape(effective_reg)}</span></span>'
            )
        st.markdown(f'<div style="text-align:right; margin-top:2px;">{pill_html}</div>', unsafe_allow_html=True)

    with hcol3:
        theme = st.session_state.get("theme", "dark")
        toggle_label = "Light Mode" if theme == "dark" else "Dark Mode"
        if st.button(toggle_label, key="global_theme_toggle_btn", width="stretch"):
            st.session_state["theme"] = "light" if theme == "dark" else "dark"
            st.rerun()

    st.markdown(
        '<div style="height:1px; background:var(--glass-border); margin:10px 0 22px 0;"></div>',
        unsafe_allow_html=True,
    )
