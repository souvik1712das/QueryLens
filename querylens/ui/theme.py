"""QueryLens v4 theme (dark, support/ops friendly)."""

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

.stApp {
    background: linear-gradient(140deg, #0f0c29 0%, #1a1040 40%, #24243e 100%);
}
.main .block-container {
    padding-top: 0.8rem !important;
    padding-bottom: 2.5rem !important;
    padding-left: 1.2rem !important;
    padding-right: 1.2rem !important;
    max-width: 100% !important;
}

[data-testid="stSidebar"] {
    background: rgba(10,8,28,0.97) !important;
    border-right: 1px solid rgba(167,139,250,0.18);
}
[data-testid="stSidebar"] label,
[data-testid="stSidebar"] p,
[data-testid="stSidebar"] .stMarkdown { color: #c4b5fd !important; }
[data-testid="stSidebar"] details {
    background: rgba(255,255,255,0.04) !important;
    border: 1px solid rgba(167,139,250,0.15) !important;
    border-radius: 10px !important;
    margin-bottom: 6px !important;
}
[data-testid="stSidebar"] details summary {
    color: #a78bfa !important;
    font-size: 0.82rem !important;
    font-weight: 600 !important;
    padding: 6px 10px !important;
}

.ql-header {
    background: linear-gradient(90deg,rgba(124,58,237,0.20),rgba(79,70,229,0.08));
    border: 1px solid rgba(167,139,250,0.24);
    border-radius: 14px;
    padding: 0.65rem 1.1rem;
    margin-bottom: 0.6rem;
    display: flex; align-items: center; gap: 12px;
}
.ql-title {
    font-size: 1.15rem; font-weight: 700; margin: 0;
    background: linear-gradient(90deg,#a78bfa,#60a5fa);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    background-clip: text;
}
.ql-sub { font-size: 0.72rem; color: #64748b; margin: 2px 0 0 0; }

.ql-chip {
    display:inline-flex; align-items:center; gap:5px;
    background:rgba(167,139,250,0.12); border:1px solid rgba(167,139,250,0.28);
    border-radius:16px; padding:2px 9px;
    color:#c4b5fd; font-size:0.72rem; font-family:'JetBrains Mono',monospace;
}
.ql-badge-ok, .ql-badge-warn, .ql-badge-err, .ql-badge-info {
    display:inline-flex; align-items:center; gap:5px;
    border-radius:20px; padding:3px 10px; font-size:0.73rem;
}
.ql-badge-ok { background:rgba(52,211,153,0.12); border:1px solid rgba(52,211,153,0.35); color:#6ee7b7; }
.ql-badge-warn { background:rgba(251,191,36,0.10); border:1px solid rgba(251,191,36,0.32); color:#fde68a; }
.ql-badge-err { background:rgba(239,68,68,0.10); border:1px solid rgba(239,68,68,0.32); color:#fca5a5; }
.ql-badge-info { background:rgba(96,165,250,0.10); border:1px solid rgba(96,165,250,0.30); color:#93c5fd; }

.ql-card {
    background:rgba(255,255,255,0.04);
    border:1px solid rgba(255,255,255,0.10);
    border-radius:14px;
    padding:0.85rem 1.0rem;
    margin:6px 0 8px;
}
.ql-card-title {
    font-size:0.76rem; font-weight:700; letter-spacing:0.06em;
    text-transform:uppercase; color:#a78bfa; margin-bottom:6px;
}
.ql-intent { font-size:0.86rem; color:#dbeafe; line-height:1.55; }
.ql-meta { display:flex; flex-wrap:wrap; gap:6px; margin:6px 0; }
.ql-small { font-size:0.74rem; color:#64748b; }
.ql-answer { font-size:0.94rem; line-height:1.65; color:#e2e8f0; }

.ql-risk-high { color:#fca5a5; font-weight:600; }
.ql-risk-medium { color:#fde68a; font-weight:600; }
.ql-risk-low { color:#6ee7b7; font-weight:600; }

.ql-welcome {
    text-align:center; padding:2.2rem 1rem; color:#64748b;
}
.ql-welcome-icon { font-size:2.6rem; margin-bottom:0.5rem; }
.ql-welcome-text { font-size:0.86rem; line-height:1.7; }

.es-box {
    background:#0d1117; border:1px solid #30363d;
    border-radius:10px; padding:0.7rem;
    font-family:'JetBrains Mono',monospace; font-size:0.72rem;
    color:#e6edf3; overflow-x:auto; white-space:pre;
}

.main textarea, .main input[type="text"], .main input[type="password"] {
    background:rgba(255,255,255,0.05) !important;
    border:1px solid rgba(255,255,255,0.10) !important;
    color:#e2e8f0 !important; border-radius:10px !important;
    font-size:0.86rem !important;
}
[data-baseweb="select"] > div {
    background:rgba(255,255,255,0.05) !important;
    border-color:rgba(255,255,255,0.10) !important;
    color:#e2e8f0 !important; border-radius:8px !important;
}
[data-baseweb="tab-list"] {
    background:rgba(255,255,255,0.04) !important; border-radius:8px;
}
[data-baseweb="tab"] { color:#64748b !important; font-size:0.8rem !important; }
[aria-selected="true"][data-baseweb="tab"] {
    color:#a78bfa !important;
    background:rgba(167,139,250,0.10) !important; border-radius:6px !important;
}
details {
    border-radius:10px !important;
    border:1px solid rgba(255,255,255,0.08) !important;
    margin-top:4px !important;
}
details summary { color:#7c91b0 !important; font-size:0.78rem !important; padding:4px 8px !important; }

::-webkit-scrollbar { width:5px; height:5px; }
::-webkit-scrollbar-thumb { background:rgba(167,139,250,0.3); border-radius:3px; }
</style>
"""
