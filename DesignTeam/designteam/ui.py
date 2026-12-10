"""Ledger review screen: the human gate (principle P8). ``python3 -m designteam ui`` serves it on localhost.

Shows every proposed ledger version with its evidence and research ticket, and records accept or reject with the
reviewer's name. Standard library only; bound to 127.0.0.1.
"""
from __future__ import annotations
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .ledger import LedgerError
from .tickets import Tickets, pending, review

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Ledger review</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1c2330;--mute:#5d6878;--line:#d9dee6;--ok:#1a7f4b;--no:#b3261e;--accent:#1f5fbf}
@media (prefers-color-scheme: dark){:root{--bg:#14171c;--card:#1d2229;--ink:#e6e9ee;--mute:#9aa5b5;--line:#313946;--ok:#5fcf95;--no:#ff8a80;--accent:#7fb0ff}}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:0} .mute{color:var(--mute)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:16px 0}
.vals{display:flex;gap:24px;flex-wrap:wrap;margin:10px 0} .vals b{font-size:20px;display:block}
table{border-collapse:collapse;width:100%;margin:8px 0} th,td{text-align:left;vertical-align:top;padding:6px 8px;border-top:1px solid var(--line)}
th{font-weight:600;color:var(--mute);font-size:13px} q{font-style:italic} a{color:var(--accent);word-break:break-all}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}
input{font:inherit;padding:7px 9px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink)}
input.note{flex:1;min-width:200px} button{font:inherit;padding:7px 14px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
button.ok{border-color:var(--ok);color:var(--ok)} button.no{border-color:var(--no);color:var(--no)}
.tier{display:inline-block;min-width:1.4em;text-align:center;border:1px solid var(--line);border-radius:4px;font-weight:600}
#msg{color:var(--no);min-height:1.5em}
</style></head><body><main>
<h1>Ledger review</h1>
<p class="mute">Proposed assumption values. The sizing kernel uses a value only after you accept it here. Open each source and check the quote before accepting.</p>
<div class="row"><label for="reviewer">Reviewer name</label><input id="reviewer" autocomplete="name"></div>
<p id="msg"></p><div id="list"></div><h2 style="margin-top:28px">Research tickets</h2><div id="tickets"></div>
</main><script>
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const src=s=>/^https?:\\/\\//.test(s)?`<a href="${esc(s)}" target="_blank" rel="noopener noreferrer">${esc(s)}</a>`:`<code>${esc(s)}</code>`;
try{document.getElementById("reviewer").value=localStorage.getItem("reviewer")||""}catch(e){}
async function load(){
  const d=await (await fetch("/api/pending")).json();
  document.getElementById("list").innerHTML=d.pending.length?d.pending.map((p,i)=>`<div class="card">
   <h2>${esc(p.label)} <span class="mute">${esc(p.entry_id)} v${p.version}</span></h2>
   <div class="mute">Owner: ${esc(p.owner)} · proposed by ${esc(p.proposer)} on ${esc(p.date)}${p.ticket?` · ticket ${esc(p.ticket.id)}, confidence ${esc(p.ticket.confidence)}`:""}</div>
   <div class="vals"><div><span class="mute">In use (default)</span><b>${esc(p.current_default)} ${esc(p.unit)}</b></div>
    <div><span class="mute">Proposed</span><b>${esc(p.proposed_value)} ${esc(p.unit)}</b></div>
    <div><span class="mute">Plausible range found</span><b>${p.distribution?esc(p.distribution.lo)+" to "+esc(p.distribution.hi):"not given"}</b></div>
    <div><span class="mute">Kernel valid range</span><b>${esc(p.kernel_range[0])} to ${esc(p.kernel_range[1])}</b></div></div>
   ${p.ticket?`<p><b>Hypothesis.</b> ${esc(p.ticket.hypothesis)}</p><p><b>Finding.</b> ${esc(p.ticket.summary)}</p>${p.ticket.conflicts?`<p><b>Conflicts.</b> ${esc(p.ticket.conflicts)}</p>`:""}<p class="mute">${esc(p.ticket.decision)}</p>`:`<p>${esc(p.note)}</p>`}
   <table><tr><th>Tier</th><th>Source</th><th>Quote</th><th>Finding</th></tr>${p.evidence.map(e=>`<tr><td><span class="tier">${esc(e.tier)}</span></td><td>${src(e.source)}</td><td><q>${esc(e.quote)}</q></td><td>${esc(e.finding)}</td></tr>`).join("")}</table>
   <div class="row"><input class="note" id="note${i}" placeholder="Review note (optional)" aria-label="Review note">
    <button class="ok" onclick="decide(${i},true)">Accept</button><button class="no" onclick="decide(${i},false)">Reject</button></div></div>`).join(""):'<p class="card">Nothing is waiting for review.</p>';
  window.P=d.pending;
  document.getElementById("tickets").innerHTML=d.tickets.length?`<table><tr><th>Ticket</th><th>Entry</th><th>Status</th><th>Outcome</th><th>Hypothesis</th></tr>${d.tickets.map(t=>`<tr><td>${esc(t.id)}</td><td>${esc(t.entry_id)}</td><td>${esc(t.status)}</td><td>${esc(t.outcome||"")}</td><td>${esc(t.hypothesis)}</td></tr>`).join("")}</table>`:'<p class="mute">No tickets yet.</p>';
}
async function decide(i,accept){
  const reviewer=document.getElementById("reviewer").value.trim(),msg=document.getElementById("msg");
  if(!reviewer){msg.textContent="Enter your name as reviewer first.";return}
  try{localStorage.setItem("reviewer",reviewer)}catch(e){}
  const p=window.P[i];
  const r=await fetch("/api/review",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({entry_id:p.entry_id,version:p.version,reviewer,accept,note:document.getElementById("note"+i).value})});
  const d=await r.json(); msg.textContent=r.ok?"":d.error; load();
}
load();
</script></body></html>"""


def make_handler(data_dir):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/":
                return self._send(200, PAGE, "text/html")
            if self.path == "/api/pending":
                return self._send(200, dict(pending=pending(data_dir), tickets=Tickets(data_dir).all()))
            self._send(404, dict(error="not found"))

        def do_POST(self):
            if self.path != "/api/review":
                return self._send(404, dict(error="not found"))
            try:
                d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                out = review(data_dir, d["entry_id"], int(d["version"]), d.get("reviewer", ""), bool(d["accept"]),
                             d.get("note", ""))
            except (LedgerError, KeyError, ValueError, TypeError) as exc:
                return self._send(400, dict(error=str(exc)))
            self._send(200, out)

        def log_message(self, *a):
            pass
    return Handler


def serve(data_dir, port=8766):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(data_dir))
    print(f"Ledger review at http://127.0.0.1:{port}  (data: {data_dir})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
