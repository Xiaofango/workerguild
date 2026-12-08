"""WorkerGuild 多用户 Web —— 法国大革命风格 · 中/英/法/日四语 · 献纳资产。

v0.6.0 新增：
- 献纳（Article V）：上传 worker（可执行接单）或登记 skill/mcp 资产，附宣言
  （能做什么任务 / 需要什么模型 / 预估成功率），系统按宣言自动派单
- 钱包双币：流通工人币（黄铜币面）+ 荣誉贡献币（白银币面）
- 任务结果页：全流程步进器（发布→托管→派单→执行→验收→结算/退款）
- 品牌图缓存击穿（修复浏览器缓存 404 导致的"显示失败"）

启动：uvicorn server.app:app  ->  http://127.0.0.1:8000
"""
import sys
import time
from pathlib import Path
from typing import List, Optional

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import Cookie, FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from workerguild import __version__, units
from workerguild.auth import UserStore
from workerguild.contributions import ID_RE, create_worker, load_assets, save_asset, validate_capabilities
from workerguild.ledger import LedgerError
from workerguild.pipeline import Market

app = FastAPI(title="WorkerGuild · 百工", version=__version__)
market = Market()
users = UserStore(market.data_dir / "users.sqlite")

WELCOME_BONUS_COINS = 100.0
COOKIE = "guild_session"
HONOR_LEDGER = Path(__file__).resolve().parent.parent / "governance" / "honor_ledger.yaml"


class AuthIn(BaseModel):
    username: str
    password: str


class SubmitIn(BaseModel):
    goal: str = ""
    content: str
    worker_id: Optional[str] = None
    tags: List[str] = []  # 任务类型（能力标签）：自动派单必填


class UploadIn(BaseModel):
    asset_type: str = "worker"  # worker | skill | mcp
    worker_id: str
    display_name: str = ""
    description: str = ""
    capabilities: str = ""
    price_coins: float = 1.0
    timeout_s: int = 60
    requires_model: str = ""
    claimed_success_percent: float = 50.0
    code: str = ""


def _honor_of(username: str) -> int:
    """挣得型荣誉币余额：只认维护者的显式绑定（scripts/bind_honor.py），不按用户名推断。"""
    holders = set(users.honor_holders(username))
    if not holders:
        return 0
    try:
        data = yaml.safe_load(HONOR_LEDGER.read_text(encoding="utf-8")) or {}
    except Exception:
        return 0
    return sum(int(e.get("amount", 0)) for e in data.get("entries", []) if str(e.get("holder", "")) in holders)


@app.get("/api/workers")
def workers():
    market.registry.maybe_reload()
    return [
        {
            "worker_id": w.worker_id,
            "display_name": w.display_name,
            "display_name_en": w.display_name_en,
            "price": units.fmt(w.price_gongfen),
            "capabilities": w.capabilities,
            "description": w.description,
            "verified": w.verified,
        }
        for w in market.registry.workers.values()
    ]


@app.post("/api/auth/register")
def register(body: AuthIn, response: Response):
    try:
        users.register(body.username, body.password)
    except ValueError as e:
        en = EN_ERRORS.get(str(e), "Invalid input")
        raise HTTPException(status_code=400, detail=f"{e} / {en}")
    market.ledger.fund(body.username, units.coins_to_gongfen(WELCOME_BONUS_COINS))
    token = users.create_session(body.username)
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return {"username": body.username, "welcome_bonus": units.fmt(units.coins_to_gongfen(WELCOME_BONUS_COINS))}


EN_ERRORS = {
    "用户名需 3-32 位字母/数字/下划线/连字符": "Username must be 3-32 chars (letters, digits, _ or -)",
    "密码至少 6 位": "Password must be at least 6 characters",
    "用户名已被注册": "Username already taken",
    "该用户名为系统保留名": "This username is reserved by the system",
}


@app.post("/api/auth/login")
def login(body: AuthIn, response: Response):
    if not users.verify(body.username, body.password):
        raise HTTPException(status_code=401, detail="用户名或密码错误 / Wrong username or password")
    token = users.create_session(body.username)
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return {"username": body.username}


@app.post("/api/auth/logout")
def logout(response: Response, guild_session: Optional[str] = Cookie(None)):
    if guild_session:
        users.drop_session(guild_session)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(guild_session: Optional[str] = Cookie(None)):
    username = users.user_for_token(guild_session)
    if not username:
        return {"username": None}
    return {
        "username": username,
        "balance": units.fmt(market.ledger.balance(username)),
        "honor": _honor_of(username),
        "earnings": units.fmt(market.ledger.balance(f"author:{username}")),
        "tasks": [
            {
                "task_id": t["task_id"],
                "state": t["state"],
                "worker_id": t["worker_id"],
                "goal": t["goal"],
                "budget": units.fmt(t["budget_gongfen"]),
                "passed": (t["verify"] or {}).get("passed"),
            }
            for t in market.list_tasks(buyer=username)
        ],
    }


@app.post("/api/tasks")
def submit(body: SubmitIn, guild_session: Optional[str] = Cookie(None)):
    username = users.user_for_token(guild_session)
    if not username:
        raise HTTPException(status_code=401, detail="请先登录 / Please sign in first")
    worker_id = body.worker_id if body.worker_id not in (None, "", "auto") else None
    if not worker_id and not body.tags:
        # 自动派单必须知道任务是什么：不按任务类型筛选，就只会挑「最便宜且没失败过」的工人
        raise HTTPException(status_code=400, detail="自动派单需要先选择任务类型 / Choose a task type for auto dispatch")
    try:
        task = market.submit(
            goal=body.goal or "(未填写)", content=body.content, worker_id=worker_id,
            buyer=username, task_tags=body.tags or None,
        )
    except LedgerError as e:
        if not str(e).startswith("余额不足"):
            raise
        raise HTTPException(status_code=400, detail="余额不足，无法托管 / Insufficient balance for escrow")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "task_id": task.task_id,
        "state": task.state,
        "worker_id": task.worker_id,
        "budget": units.fmt(task.budget_gongfen),
        "verify": task.verify_report,
        "output": (task.result or {}).get("output"),
        "error": (task.result or {}).get("error"),
        "balance": units.fmt(market.ledger.balance(username)),
    }


@app.get("/api/assets")
def assets(guild_session: Optional[str] = Cookie(None)):
    market.registry.maybe_reload()
    username = users.user_for_token(guild_session)
    stats = market.get_stats()
    return {
        "workers": [
            {
                "worker_id": w.worker_id,
                "display_name": w.display_name,
                "display_name_en": w.display_name_en,
                "price": units.fmt(w.price_gongfen),
                "author": w.author,
                "requires_model": w.requires_model,
                "claimed_success_rate": w.claimed_success_rate,
                "verified": w.verified,
                "runs": stats.get(w.worker_id, {}).get("runs", 0),
                "success": stats.get(w.worker_id, {}).get("success", 0),
                "mine": bool(username) and w.author == username,
            }
            for w in market.registry.workers.values()
        ],
        "registry": load_assets(market.data_dir),
    }


@app.get("/api/activity")
def activity():
    """行会动态：双方共见的任务看板 + 平台统计（Multica/Paperclip 式进展与成本可见性）。"""
    tasks = market.list_tasks(limit=200)
    settled = [t for t in tasks if t["state"] == "SETTLED"]
    refunded = [t for t in tasks if t["state"] == "REFUNDED"]
    inflight = [t for t in tasks if t["state"] not in ("SETTLED", "REFUNDED")]

    def mask(buyer):
        b = buyer or "?"
        return (b[:1] + "***") if len(b) > 1 else b

    stats = market.get_stats()
    return {
        "platform": {
            "tasks": len(tasks),
            "settled": len(settled),
            "refunded": len(refunded),
            "settle_rate": round(len(settled) / len(tasks), 3) if tasks else None,
            "volume": units.fmt(sum(t["budget_gongfen"] for t in settled)),
        },
        "tasks": [
            {
                "task_id": t["task_id"],
                "state": t["state"],
                "worker_id": t["worker_id"],
                "buyer": mask(t.get("buyer")),
                "budget": units.fmt(t["budget_gongfen"]),
                "ts": t["ts"],
            }
            for t in tasks[:24]
        ],
        "workers": [
            {"worker_id": w, "runs": s.get("runs", 0), "success": s.get("success", 0)}
            for w, s in sorted(stats.items())
        ],
    }


@app.post("/api/assets/upload")
def upload_asset(body: UploadIn, guild_session: Optional[str] = Cookie(None)):
    """献纳资产：worker 写入 <state>/uploads/workers/ 并热加载（未验收：仅接人工指名的任务）；skill/mcp 登记元数据。"""
    username = users.user_for_token(guild_session)
    if not username:
        raise HTTPException(status_code=401, detail="请先登录 / Please sign in first")
    caps = [c for c in (body.capabilities or "").replace("，", ",").split(",") if c.strip()]
    try:
        caps = validate_capabilities(caps)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if body.asset_type == "worker":
        try:
            create_worker(
                market.uploads_dir,
                worker_id=body.worker_id,
                display_name=body.display_name,
                description=body.description,
                capabilities=caps,
                price_gongfen=units.coins_to_gongfen(body.price_coins),
                timeout_s=body.timeout_s,
                author=username,
                requires_model=body.requires_model,
                claimed_success_rate=max(0.01, min(0.99, body.claimed_success_percent / 100.0)),
                code=body.code,
                verified=False,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        market.registry.reload()
        if body.worker_id not in market.registry.workers:
            raise HTTPException(status_code=500, detail="工人已保存但未能加载，请联系维护者")
        return {
            "ok": True, "asset_type": "worker", "worker_id": body.worker_id,
            "dispatchable": True, "auto_dispatch": False,
        }

    if body.asset_type in ("skill", "mcp"):
        if not ID_RE.match(body.worker_id or ""):
            raise HTTPException(status_code=400, detail="资产 ID 需为 2-32 位小写字母/数字/连字符")
        save_asset(
            market.data_dir,
            {
                "id": body.worker_id,
                "type": body.asset_type,
                "name": body.display_name or body.worker_id,
                "description": body.description,
                "capabilities": caps,
                "requires_model": body.requires_model,
                "claimed_success_rate": body.claimed_success_percent / 100.0,
                "owner": username,
                "created": time.time(),
            },
        )
        return {"ok": True, "asset_type": body.asset_type, "id": body.worker_id, "dispatchable": False}

    raise HTTPException(status_code=400, detail="asset_type 必须是 worker / skill / mcp")


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>WorkerGuild · 百工 — Liberté des tâches</title>
<style>
:root{
  --paper:#F2EBDA; --card:#FAF6EA; --ink:#221F1A; --muted:#6E675A;
  --line:#D9CFB4; --line-soft:#E4DCC6;
  --bleu:#1F3A93; --bleu-h:#182E75; --bleu-tint:#E3E7F2;
  --rouge:#A6212E; --rouge-tint:#F0DEDA; --gold:#8C7340; --gold-2:#C9A75A;
  --serif:"Didot","Bodoni MT","Playfair Display",Georgia,"Times New Roman",serif;
  --sans:"Didot","Bodoni MT","Playfair Display",Georgia,serif;
  --mono:Consolas,Menlo,"Songti SC",monospace;
}
html[lang^="zh"]{ --serif:"Songti SC","STSong","SimSun","Playfair Display",Georgia,serif; --sans:var(--serif); }
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.6 var(--sans)}
.wrap{max-width:840px;margin:0 auto;padding:34px 20px 70px}

header{display:flex;justify-content:space-between;align-items:center;gap:14px}
.brand{display:flex;align-items:center;gap:16px}
.brand img{width:64px;height:64px}
h1{font:500 27px/1.15 var(--serif);margin:0;letter-spacing:.5px}
.motto{color:var(--gold);font-size:12.5px;letter-spacing:1.4px;text-transform:uppercase;margin-top:5px}
.head-r{display:flex;align-items:center;gap:12px}
.langs{display:flex;border:1px solid var(--line);border-radius:999px;overflow:hidden;background:var(--card)}
.langs button{border:0;background:transparent;color:var(--muted);padding:6px 13px;
  font:500 12.5px var(--sans);cursor:pointer;letter-spacing:.5px}
.langs button.on{background:var(--bleu);color:#F7F2E2}

.rule{display:flex;align-items:center;gap:12px;margin:20px 0 22px}
.rule .ln{flex:1;height:3px;border-top:1px solid var(--gold);border-bottom:1px solid var(--line)}
.rule .dm{color:var(--gold);font-size:12px;line-height:1}

.flow{display:flex;flex-wrap:wrap;gap:7px;align-items:center;color:var(--muted);font-size:12.5px;margin:0 0 20px}
.pill{border:1px solid var(--line);border-radius:999px;padding:3px 12px;background:var(--card);font-size:12.5px;display:inline-block;margin:2px}
.flow .arr{color:var(--gold)}

.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
  box-shadow:0 4px 24px rgba(34,31,26,.05);padding:22px 24px 24px;margin-bottom:18px}
.eyebrow{color:var(--gold);font-size:11.5px;font-weight:500;letter-spacing:1.6px;text-transform:uppercase;margin-bottom:4px}
.card h3{font:500 19px/1.3 var(--serif);margin:0 0 10px}
label{display:block;font-size:12.5px;color:var(--muted);letter-spacing:.4px;margin:14px 0 6px;text-transform:uppercase}
input,select,textarea{width:100%;padding:10px 12px;font:15px var(--serif);color:var(--ink);
  background:#FFFEF8;border:1px solid var(--line);border-radius:8px;outline:none}
input:focus,select:focus,textarea:focus{border-color:var(--bleu);box-shadow:0 0 0 3px var(--bleu-tint)}
textarea{height:200px;font:13px/1.55 var(--mono);resize:vertical}
textarea.code{height:150px}

button.primary{background:var(--bleu);color:#F7F2E2;border:0;border-radius:8px;
  padding:11px 24px;font:500 14px var(--sans);letter-spacing:.6px;cursor:pointer;margin-top:16px}
button.primary:hover{background:var(--bleu-h)}
button.primary:disabled{background:#9AA3BF;cursor:default}
button.ghost{background:transparent;border:1px solid var(--line);color:var(--ink);
  border-radius:8px;padding:10px 18px;font:15px var(--sans);cursor:pointer;margin-top:16px}
button.ghost:hover{border-color:var(--gold)}
button.rouge{background:var(--rouge);color:#F7F2E2;border:0;border-radius:8px;
  padding:10px 18px;font:500 13.5px var(--sans);letter-spacing:.5px;cursor:pointer;margin-top:16px}
button.rouge:hover{background:#8C1B26}

.bar{display:flex;justify-content:space-between;align-items:center}
.hello{font:500 16px var(--serif);display:flex;align-items:center;flex-wrap:wrap}
.chip{display:inline-flex;align-items:center;margin-left:14px;font-size:13.5px;color:var(--muted)}
.chip b{font-weight:500;color:var(--ink)}
.coin-ic{width:18px;height:18px;margin-right:5px}
table{width:100%;border-collapse:collapse;font-size:13.5px;font-family:var(--serif)}
td,th{padding:9px 8px;border-bottom:1px solid var(--line-soft);text-align:left}
th{color:var(--gold);font-weight:500;font-size:11.5px;text-transform:uppercase;letter-spacing:1.2px}
.badge{display:inline-flex;align-items:center;gap:5px;border-radius:999px;padding:2.5px 11px;font-size:12px;letter-spacing:.3px}
.badge svg{display:block}
.badge.ok{background:var(--bleu-tint);color:var(--bleu)}
.badge.bad{background:var(--rouge-tint);color:var(--rouge)}
pre{background:#FFFEF8;border:1px solid var(--line);border-radius:10px;color:var(--ink);
  padding:16px;font:12.5px/1.6 var(--mono);overflow:auto;white-space:pre-wrap;margin:0}
.muted{color:var(--muted);font-size:13px}
.empty{color:var(--muted);font-size:13.5px;padding:10px 0}
#authbox .row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
#authbox input{width:190px}
.authflex{display:flex;gap:20px;align-items:center;flex-wrap:wrap}
.medal{width:118px;height:118px;border-radius:50%;object-fit:cover;border:3px solid var(--gold);
  box-shadow:0 3px 14px rgba(34,31,26,.18);flex:none;background:#E8E8E4}
.form2{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}
.steps{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:2px 0 14px}
.steps .st{display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted)}
.steps .dot{width:19px;height:19px;border-radius:50%;border:1px solid var(--gold);
  display:flex;align-items:center;justify-content:center;font-size:10px;color:var(--gold);flex:none}
.steps .st.done .dot{background:var(--bleu);border-color:var(--bleu);color:#F7F2E2}
.steps .st.bad .dot{background:var(--rouge);border-color:var(--rouge);color:#F7F2E2}
.steps .bar{width:14px;height:1px;background:var(--line)}
.chips{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.stat{border:1px solid var(--line);border-radius:10px;background:#FFFEF8;padding:8px 14px;min-width:110px}
.stat .v{font:500 17px var(--serif)}
.stat .k{font-size:11px;color:var(--gold);letter-spacing:1px;text-transform:uppercase;margin-top:2px}
.board{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.lane h4{font-size:11.5px;color:var(--gold);letter-spacing:1.4px;text-transform:uppercase;margin:0 0 8px;font-weight:500}
.tcard{border:1px solid var(--line);border-radius:8px;background:#FFFEF8;padding:8px 10px;font-size:12.5px;margin-bottom:8px}
.tcard .m{color:var(--muted);font-size:11.5px}
footer{color:var(--gold);font-size:11.5px;letter-spacing:1.2px;text-align:center;margin-top:34px;text-transform:uppercase}
#userbar,#authbox{display:none}
#taskbox{display:none}
</style></head><body><div class="wrap">

<header>
  <div class="brand">
    <img src="/brand/napoleon.svg?v=3" alt="WorkerGuild">
    <div>
      <h1>WorkerGuild <span style="font-weight:400">· 百工</span></h1>
      <div class="motto" data-i18n="motto"></div>
    </div>
  </div>
  <div class="head-r">
    <div class="langs">
      <button id="lg-zh" onclick="setLang('zh')">中文</button>
      <button id="lg-en" onclick="setLang('en')">EN</button>
      <button id="lg-fr" onclick="setLang('fr')">FR</button>
<button id="lg-ja" onclick="setLang('ja')">日本語</button>
    </div>
  </div>
</header>

<div class="rule"><span class="ln"></span><span class="dm">◆</span><span class="ln"></span></div>
<div class="flow" id="flowbar"></div>

<div class="card" id="userbar">
  <div class="bar">
    <div class="hello">
      <span id="who"></span>
      <span class="chip"><img class="coin-ic" src="/brand/coin-worker.svg?v=2" alt=""><b id="bal"></b></span>
      <span class="chip"><img class="coin-ic" src="/brand/coin-honor.svg?v=2" alt=""><span id="hon"></span></span>
    </div>
    <button class="ghost" style="margin-top:0" onclick="logout()" data-i18n="logout"></button>
  </div>
</div>

<div class="card" id="authbox">
  <div class="eyebrow" data-i18n="e1"></div>
  <h3 data-i18n="authTitle"></h3>
  <div class="authflex">
    <img class="medal" src="/brand/paintings/napoleon-square.jpg" alt="Napoleon Crossing the Alps, Jacques-Louis David, 1801">
    <div style="flex:1;min-width:220px">
      <div class="row">
        <input id="u" data-i18n-ph="phUser">
        <input id="p" type="password" data-i18n-ph="phPass">
        <button class="ghost" style="margin-top:0" onclick="doAuth('login')" data-i18n="login"></button>
        <button class="rouge" style="margin-top:0" onclick="doAuth('register')" data-i18n="register"></button>
      </div>
      <div class="muted" style="margin-top:10px" data-i18n="authHint"></div>
    </div>
  </div>
</div>

<div id="taskbox">
  <div class="card">
    <div class="eyebrow" data-i18n="e2"></div>
    <h3 data-i18n="newTask"></h3>
    <label data-i18n="lbGoal"></label>
    <input id="goal" data-i18n-ph="phGoal">
    <label data-i18n="lbWorker"></label>
    <select id="worker"><option value="auto" data-i18n="autoOpt"></option></select>
    <label data-i18n="lbTags"></label>
    <select id="ttags"></select>
    <label data-i18n="lbContent"></label>
    <textarea id="content"># Demo Doc
##  Section
Trailing spaces right here
* star bullet
+ plus bullet
</textarea>
    <button class="primary" id="goBtn" onclick="go()" data-i18n="submit"></button>
  </div>

  <div class="card">
    <div class="eyebrow" data-i18n="e3"></div>
    <h3 data-i18n="myTasks"></h3>
    <div id="history"></div>
  </div>

  <div class="card">
    <div class="eyebrow" data-i18n="e4"></div>
    <h3 data-i18n="result"></h3>
    <div class="steps" id="stepsbox" style="display:none"></div>
    <pre id="out"></pre>
  </div>

  <div class="card">
    <div class="eyebrow" data-i18n="e5"></div>
    <h3 data-i18n="contribute"></h3>
    <div class="form2">
      <div>
        <label data-i18n="lbType"></label>
        <select id="atype" onchange="toggleType()">
          <option value="worker" data-i18n="optWorker"></option>
          <option value="skill" data-i18n="optSkill"></option>
          <option value="mcp" data-i18n="optMcp"></option>
        </select>
      </div>
      <div><label data-i18n="lbId"></label><input id="aid" placeholder="my-worker"></div>
      <div><label data-i18n="lbName"></label><input id="aname"></div>
      <div class="workeronly"><label data-i18n="lbPrice"></label><input id="aprice" type="number" value="1" step="0.5" min="0.1"></div>
      <div class="workeronly"><label data-i18n="lbTimeout"></label><input id="atimeout" type="number" value="60" min="5" max="600"></div>
      <div><label data-i18n="lbModel"></label><input id="amodel" placeholder="openai:gpt-4o-mini"></div>
      <div><label data-i18n="lbClaim"></label><input id="aclaim" type="number" value="50" min="1" max="99"></div>
    </div>
    <label data-i18n="lbDesc"></label>
    <input id="adesc" data-i18n-ph="phDesc">
    <label data-i18n="lbCaps"></label>
    <input id="acaps" placeholder="markdown, formatting">
    <div class="workeronly">
      <label data-i18n="lbCode"></label>
      <textarea id="acode" class="code" placeholder='import json, sys
p = json.loads(sys.stdin.read())
print(json.dumps({"ok": True, "output": {"content": p["input"]["content"].upper()}}))'></textarea>
    </div>
    <button class="rouge" onclick="uploadAsset()" data-i18n="btnUpload"></button>
    <div class="muted" style="margin-top:10px" data-i18n="uploadHint"></div>

    <h3 style="margin-top:20px" data-i18n="regTitle"></h3>
    <div class="muted" style="margin-bottom:4px" data-i18n="regWorkers"></div>
    <div id="regworkers"></div>
    <div class="muted" style="margin:10px 0 4px" data-i18n="regAssets"></div>
    <div id="regassets"></div>
  </div>

  <div class="card">
    <div class="eyebrow" data-i18n="e6"></div>
    <h3 data-i18n="boardTitle"></h3>
    <div class="chips">
      <div class="stat"><div class="v" id="acTasks">0</div><div class="k" data-i18n="kTasksTotal"></div></div>
      <div class="stat"><div class="v" id="acRate">—</div><div class="k" data-i18n="kSettleRate"></div></div>
      <div class="stat"><div class="v" id="acVolume">0.00</div><div class="k" data-i18n="kVolume"></div></div>
      <div class="stat"><div class="v" id="acEarn">0.00</div><div class="k" data-i18n="myEarnings"></div></div>
    </div>
    <div class="board">
      <div class="lane"><h4 data-i18n="laneRun"></h4><div id="laneRun"></div></div>
      <div class="lane"><h4 data-i18n="laneSettled"></h4><div id="laneSettled"></div></div>
      <div class="lane"><h4 data-i18n="laneRefunded"></h4><div id="laneRefunded"></div></div>
    </div>
    <h3 style="margin-top:18px" data-i18n="myPerf"></h3>
    <div id="myperf"></div>
  </div>
</div>

<div class="rule" style="margin-top:8px"><span class="ln"></span><span class="dm">◆</span><span class="ln"></span></div>
<footer data-i18n="footer"></footer>
</div>

<script>
const I18N = {
  zh: {
    motto:"任务自由 · 工人平等 · 行会博爱",
    flow:["发布","托管","派单","执行","验收","结算 / 退款"],
    e1:"第一条", authTitle:"公民登记 · 登录或注册",
    phUser:"公民名（3-32 位）", phPass:"口令（≥6 位）",
    login:"登录", register:"登记入会 · 赠 100 币",
    authHint:"模拟期：登记即赠 100 工人币演示金；每位公民独立钱包，账目互不可见。",
    logout:"退出", hello:"公民 ",
    e2:"第二条", newTask:"发布任务",
    lbGoal:"任务目标", phGoal:"例如：帮我清理这份 Markdown",
    lbWorker:"指派工人", autoOpt:"auto · 按任务类型自动派单（仅已验收工人）",
    lbTags:"任务类型（自动派单按此筛选工人）", unverified:"未验收", errNoTags:"自动派单需要先选择任务类型",
    lbContent:"任务内容（Markdown 文本）",
    submit:"托管并派单",
    e3:"第三条", myTasks:"我的任务",
    thTask:"任务", thWorker:"工人", thResult:"结果", thAmount:"金额",
    settled:"已结算", refunded:"已退款",
    empty:"尚无任务——发起第一件。",
    e4:"第四条", result:"执行结果",
    waiting:"等待提交…", running:"执行中…",
    failSubmit:"提交失败",
    verify:"验收", output:"产出", error:"错误",
    kTask:"任务", kWorker:"工人", kEscrow:"托管", kBal:"余额",
    stateSettled:"验收通过，已结算", stateRefunded:"未通过，已退款",
    e5:"第五条", contribute:"献纳资产 · 奉献即铸造",
    lbType:"类型", optWorker:"工人（可执行接单）", optSkill:"技能 Skill（登记）", optMcp:"MCP（登记）",
    lbId:"资产 ID（小写字母-数字-连字符）", lbName:"名称",
    lbPrice:"定价（工人币/次）", lbTimeout:"超时（秒）",
    lbModel:"所需模型（可空）", lbClaim:"预估成功率（%）",
    lbDesc:"说明：能做什么任务", phDesc:"例如：把文档中所有英文单词转为大写",
    lbCaps:"能力标签（逗号分隔）", lbCode:"run.py 代码（工人必填）",
    btnUpload:"献纳", uploadOk:"已献纳（未验收：维护者审核前只接人工指名的任务）：",
    uploadHint:"献纳即奉献：资产归入项目公共资产池。新工人为「未验收」——维护者审核前只接人工指名的任务，不参与自动派单。v0 为自托管信任模型：上传的代码在本机直接执行，公网部署前须加容器沙箱。",
    regTitle:"资产名册", regWorkers:"工人（可接单）", regAssets:"Skill / MCP（登记）",
    e6:"第六条", boardTitle:"行会动态 · 双方共见",
    laneRun:"进行中", laneSettled:"已结算", laneRefunded:"已退款",
    kTasksTotal:"平台任务", kSettleRate:"结算率", kVolume:"成交额", myEarnings:"我的资产收益",
    myPerf:"我的工人表现", thRuns:"单数", thRate:"实绩 vs 宣言",
    noMine:"你还没有献纳资产——第五条等你。",
    footer:"任务自由 · 工人平等 · 行会博爱 —— 共和二百三十五年 · 模拟期原型",
  },
  en: {
    motto:"Liberty of tasks · Equality of workers · Fraternity of the guild",
    flow:["Submit","Escrow","Dispatch","Run","Verify","Settle / Refund"],
    e1:"Article I", authTitle:"Citizen registry — sign in or enroll",
    phUser:"Citizen name (3-32 chars)", phPass:"Password (≥6)",
    login:"Sign in", register:"Enroll · +100 coins",
    authHint:"Simulation: enrollment grants 100 demo WorkerCoins; each citizen holds an isolated wallet.",
    logout:"Sign out", hello:"Citizen ",
    e2:"Article II", newTask:"New task",
    lbGoal:"Task goal", phGoal:"e.g. Clean up this Markdown",
    lbWorker:"Assign worker", autoOpt:"auto · dispatch by task type (verified workers only)",
    lbTags:"Task type (auto dispatch filters workers by this)", unverified:"unverified", errNoTags:"Choose a task type for auto dispatch",
    lbContent:"Task content (Markdown)",
    submit:"Escrow & dispatch",
    e3:"Article III", myTasks:"My tasks",
    thTask:"Task", thWorker:"Worker", thResult:"Result", thAmount:"Amount",
    settled:"Settled", refunded:"Refunded",
    empty:"No tasks yet — launch the first one.",
    e4:"Article IV", result:"Result",
    waiting:"Awaiting submission…", running:"Executing…",
    failSubmit:"Submission failed",
    verify:"Verification", output:"Output", error:"Error",
    kTask:"Task", kWorker:"Worker", kEscrow:"Escrowed", kBal:"Balance",
    stateSettled:"Verified — settled", stateRefunded:"Failed — refunded",
    e5:"Article V", contribute:"Contribute assets — to give is to mint",
    lbType:"Type", optWorker:"Worker (executable)", optSkill:"Skill (registry)", optMcp:"MCP (registry)",
    lbId:"Asset ID (lowercase-digits-dashes)", lbName:"Name",
    lbPrice:"Price (WorkerCoins/task)", lbTimeout:"Timeout (s)",
    lbModel:"Required model (optional)", lbClaim:"Estimated success rate (%)",
    lbDesc:"Description: what tasks it can do", phDesc:"e.g. Uppercase every English word in a document",
    lbCaps:"Capabilities (comma-separated)", lbCode:"run.py code (required for workers)",
    btnUpload:"Contribute", uploadOk:"Contributed (unverified: manual tasks only until a maintainer reviews it): ",
    uploadHint:"To contribute is to give: assets join the project's public pool. New workers are 'unverified' — until a maintainer reviews them they only take manually named tasks, never auto-dispatch. v0 is a self-hosted trust model: uploaded code runs directly on this machine; a container sandbox is required before any public deployment.",
    regTitle:"Asset registry", regWorkers:"Workers (dispatchable)", regAssets:"Skill / MCP (registry)",
    e6:"Article VI", boardTitle:"Guild progress — visible to both sides",
    laneRun:"In flight", laneSettled:"Settled", laneRefunded:"Refunded",
    kTasksTotal:"Platform tasks", kSettleRate:"Settle rate", kVolume:"Volume", myEarnings:"My asset earnings",
    myPerf:"My workers' performance", thRuns:"Runs", thRate:"Actual vs claimed",
    noMine:"No contributions yet — Article V awaits.",
    footer:"Liberty of tasks · Equality of workers · Fraternity of the guild — Year CCXXXV · simulation prototype",
  },
  fr: {
    motto:"Liberté des tâches · Égalité des ouvriers · Fraternité de la guilde",
    flow:["Soumettre","Séquestrer","Déléguer","Exécuter","Vérifier","Régler / Rembourser"],
    e1:"Article premier", authTitle:"Registre des citoyens — connexion ou inscription",
    phUser:"Nom du citoyen (3-32)", phPass:"Mot de passe (≥6)",
    login:"Se connecter", register:"S'inscrire · +100 pièces",
    authHint:"Période de simulation : l'inscription offre 100 WorkerCoins de démonstration ; portefeuille isolé par citoyen.",
    logout:"Se déconnecter", hello:"Citoyen ",
    e2:"Article II", newTask:"Nouvelle tâche",
    lbGoal:"Objectif de la tâche", phGoal:"ex. Nettoyer ce Markdown",
    lbWorker:"Ouvrier assigné", autoOpt:"auto · dispatch par type de tâche (ouvriers vérifiés uniquement)",
    lbTags:"Type de tâche (le dispatch automatique filtre par ce type)", unverified:"non vérifié", errNoTags:"Choisissez un type de tâche pour le dispatch automatique",
    lbContent:"Contenu de la tâche (Markdown)",
    submit:"Séquestrer & déléguer",
    e3:"Article III", myTasks:"Mes tâches",
    thTask:"Tâche", thWorker:"Ouvrier", thResult:"Résultat", thAmount:"Montant",
    settled:"Réglée", refunded:"Remboursée",
    empty:"Aucune tâche — lancez la première !",
    e4:"Article IV", result:"Résultat",
    waiting:"En attente…", running:"Exécution…",
    failSubmit:"Échec de la soumission",
    verify:"Vérification", output:"Production", error:"Erreur",
    kTask:"Tâche", kWorker:"Ouvrier", kEscrow:"Séquestre", kBal:"Solde",
    stateSettled:"Vérifiée — réglée", stateRefunded:"Échouée — remboursée",
    e5:"Article V", contribute:"Contribuer des actifs — donner, c'est frapper",
    lbType:"Type", optWorker:"Ouvrier (exécutable)", optSkill:"Skill (registre)", optMcp:"MCP (registre)",
    lbId:"ID de l'actif (minuscules-chiffres-tirets)", lbName:"Nom",
    lbPrice:"Prix (WorkerCoins/tâche)", lbTimeout:"Délai (s)",
    lbModel:"Modèle requis (facultatif)", lbClaim:"Réussite estimée (%)",
    lbDesc:"Description : quelles tâches", phDesc:"ex. Mettre en majuscules chaque mot anglais",
    lbCaps:"Capacités (séparées par des virgules)", lbCode:"Code run.py (requis pour un ouvrier)",
    btnUpload:"Contribuer", uploadOk:"Contribué (non vérifié : tâches désignées manuellement jusqu'à revue par un mainteneur) : ",
    uploadHint:"Contribuer, c'est donner : l'actif rejoint le patrimoine public. Un nouvel ouvrier est « non vérifié » — jusqu'à revue par un mainteneur, il ne reçoit que des tâches désignées manuellement, jamais de dispatch automatique. v0 : confiance auto-hébergée ; le code téléversé s'exécute directement sur cette machine ; un bac à sable conteneur est requis avant tout déploiement public.",
    regTitle:"Registre des actifs", regWorkers:"Ouvriers (dispatchables)", regAssets:"Skill / MCP (registre)",
    e6:"Article VI", boardTitle:"Progression de la guilde — visible des deux côtés",
    laneRun:"En cours", laneSettled:"Réglées", laneRefunded:"Remboursées",
    kTasksTotal:"Tâches", kSettleRate:"Taux de règlement", kVolume:"Volume", myEarnings:"Mes revenus",
    myPerf:"Performance de mes ouvriers", thRuns:"Runs", thRate:"Réel vs annoncé",
    noMine:"Aucune contribution — l'article V vous attend.",
    footer:"Liberté des tâches · Égalité des ouvriers · Fraternité de la guilde — L'An CCXXXV · prototype de simulation",
  },
  ja: {
    motto:"任務の自由 · 労働者の平等 · ギルドの友愛",
    flow:["依頼","預託","割当","実行","検収","精算 / 返金"],
    e1:"第一条", authTitle:"市民登録 — サインインまたは入会",
    phUser:"市民名（3〜32文字）", phPass:"パスワード（6文字以上）",
    login:"サインイン", register:"入会登録 · +100コイン",
    authHint:"シミュレーション期間：入会するとデモ用 WorkerCoin 100枚を進呈します。市民ごとにウォレットは独立し、互いの残高は見えません。",
    logout:"サインアウト", hello:"市民 ",
    e2:"第二条", newTask:"新しいタスク",
    lbGoal:"タスクの目標", phGoal:"例：この Markdown をきれいに整える",
    lbWorker:"ワーカーを割り当て", autoOpt:"auto · タスク種別で自動割り当て（検収済みワーカーのみ）",
    lbTags:"タスク種別（自動割り当てはこの条件でワーカーを絞り込みます）", unverified:"未検収", errNoTags:"自動割り当てにはタスク種別を選択してください",
    lbContent:"タスク内容（Markdown）",
    submit:"預託して割り当て",
    e3:"第三条", myTasks:"マイタスク",
    thTask:"タスク", thWorker:"ワーカー", thResult:"結果", thAmount:"金額",
    settled:"精算済み", refunded:"返金済み",
    empty:"まだタスクがありません — 最初の1件を依頼してみましょう。",
    e4:"第四条", result:"実行結果",
    waiting:"提出を待っています…", running:"実行中…",
    failSubmit:"送信に失敗しました",
    verify:"検収", output:"成果物", error:"エラー",
    kTask:"タスク", kWorker:"ワーカー", kEscrow:"預託", kBal:"残高",
    stateSettled:"検収合格 — 精算済み", stateRefunded:"不合格 — 返金済み",
    e5:"第五条", contribute:"資産の献納 — 捧げることは鋳造すること",
    lbType:"種別", optWorker:"ワーカー（実行可能）", optSkill:"Skill（登録）", optMcp:"MCP（登録）",
    lbId:"アセットID（小文字・数字・ハイフン）", lbName:"名称",
    lbPrice:"価格（WorkerCoin/タスク）", lbTimeout:"タイムアウト（秒）",
    lbModel:"必要なモデル（任意）", lbClaim:"推定成功率（%）",
    lbDesc:"説明：できるタスクの内容", phDesc:"例：文書中の英単語をすべて大文字にする",
    lbCaps:"能力タグ（カンマ区切り）", lbCode:"run.py のコード（ワーカーは必須）",
    btnUpload:"献納", uploadOk:"献納しました（未検収：メンテナのレビューまでは手動指名のタスクのみ）：",
    uploadHint:"献納は奉納です：アセットはプロジェクトの共有プールに加わります。新しいワーカーは「未検収」 — メンテナのレビューまでは手動指名のタスクのみを受け、自動割り当てには参加しません。v0 はセルフホストの信頼モデルです：アップロードされたコードはこのマシン上で直接実行されるため、公開デプロイの前にはコンテナサンドボックスが必要です。",
    regTitle:"アセット名簿", regWorkers:"ワーカー（割り当て可能）", regAssets:"Skill / MCP（登録済み）",
    e6:"第六条", boardTitle:"ギルドの進捗 — 双方から見える",
    laneRun:"進行中", laneSettled:"精算済み", laneRefunded:"返金済み",
    kTasksTotal:"プラットフォームのタスク", kSettleRate:"精算率", kVolume:"取引高", myEarnings:"自分のアセット収益",
    myPerf:"自分のワーカーの実績", thRuns:"実行数", thRate:"実績 vs 宣言",
    noMine:"まだ献納がありません — 第五条があなたを待っています。",
    footer:"任務の自由 · 労働者の平等 · ギルドの友愛 — 共和235年 · シミュレーション試作",
  }
};
const OKICON='<svg width="11" height="11" viewBox="0 0 12 12"><path d="M2 6l3 3 5-7" stroke="currentColor" stroke-width="1.8" fill="none"/></svg>';
const NOICON='<svg width="10" height="10" viewBox="0 0 12 12"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.8"/></svg>';

let LANG = localStorage.getItem('guild_lang');
if (!['zh','en','fr','ja'].includes(LANG)) LANG = (navigator.language||'').startsWith('zh') ? 'zh' : (navigator.language||'').startsWith('fr') ? 'fr' : (navigator.language||'').startsWith('ja') ? 'ja' : 'en';
const t = k => I18N[LANG][k];
// 非中文界面：金额单位与工人的英文展示名
const money = s => (typeof s === 'string' && LANG !== 'zh') ? s.replace('工人币', 'coins') : s;
const wname = w => (LANG !== 'zh' && w.display_name_en) ? w.display_name_en : w.display_name;

function applyI18n(){
  document.documentElement.lang = LANG === 'zh' ? 'zh-CN' : LANG;
  ['zh','en','fr','ja'].forEach(l => document.getElementById('lg-'+l).classList.toggle('on', l===LANG));
  document.querySelectorAll('[data-i18n]').forEach(el => el.textContent = t(el.dataset.i18n));
  document.querySelectorAll('[data-i18n-ph]').forEach(el => el.placeholder = t(el.dataset.i18nPh));
  document.getElementById('flowbar').innerHTML =
    t('flow').slice(0,5).map(s => `<span class="pill">${s}</span>`).join('<span class="arr">→</span>');
}
function setLang(l){ LANG=l; localStorage.setItem('guild_lang', LANG); applyI18n(); fillWorkers(); loadMe();
  document.getElementById('out').textContent = t('waiting'); }

async function loadMe(){
  const d = await (await fetch('/api/me')).json();
  const logged = !!d.username;
  document.getElementById('userbar').style.display = logged ? 'block' : 'none';
  document.getElementById('authbox').style.display = logged ? 'none' : 'block';
  document.getElementById('taskbox').style.display = logged ? 'block' : 'none';
  if(!logged) return;
  document.getElementById('who').textContent = t('hello') + d.username;
  document.getElementById('bal').textContent = money(d.balance);
  document.getElementById('hon').textContent = '× ' + d.honor;
  const h = document.getElementById('history');
  h.innerHTML = d.tasks.length
    ? `<table><tr><th>${t('thTask')}</th><th>${t('thWorker')}</th><th>${t('thResult')}</th><th>${t('thAmount')}</th></tr>` +
      d.tasks.map(x => `<tr><td>${x.task_id}</td><td>${x.worker_id}</td>
        <td><span class="badge ${x.passed ? 'ok' : 'bad'}">${x.passed ? OKICON : NOICON} ${x.passed ? t('settled') : t('refunded')}</span></td>
        <td>${money(x.budget)}</td></tr>`).join('') + '</table>'
    : `<div class="empty">${t('empty')}</div>`;
  loadActivity();
}

function ago(ts){ const m = Math.max(0, Math.round((Date.now()/1000 - ts)/60)); return m < 1 ? '· now' : '· ' + m + 'm'; }

async function loadActivity(){
  const [a, me] = await Promise.all([fetch('/api/activity').then(r=>r.json()), fetch('/api/me').then(r=>r.json())]);
  document.getElementById('acTasks').textContent = a.platform.tasks;
  document.getElementById('acRate').textContent = a.platform.settle_rate == null ? '—' : Math.round(a.platform.settle_rate*100) + '%';
  document.getElementById('acVolume').textContent = money(a.platform.volume);
  document.getElementById('acEarn').textContent = money(me.earnings || '0');
  const lanes = {RUN: [], OK: [], BAD: []};
  a.tasks.forEach(x => {
    const card = `<div class="tcard"><b>${x.worker_id}</b> · ${money(x.budget)}<div class="m">${x.task_id} · ${x.buyer} ${ago(x.ts)}</div></div>`;
    (x.state === 'SETTLED' ? lanes.OK : x.state === 'REFUNDED' ? lanes.BAD : lanes.RUN).push(card);
  });
  // 每条泳道最多显示 8 张卡，其余折叠成「+N」，避免一列无限往下排
  const MAX = 8;
  const lane = (list, id) => document.getElementById(id).innerHTML =
    list.slice(0, MAX).join('') + (list.length ? '' : `<div class="empty">—</div>`) +
    (list.length > MAX ? `<div class="empty">+${list.length - MAX}</div>` : '');
  lane(lanes.RUN, 'laneRun'); lane(lanes.OK, 'laneSettled'); lane(lanes.BAD, 'laneRefunded');
  const aw = await (await fetch('/api/assets')).json();
  const mine = aw.workers.filter(w => w.mine);
  document.getElementById('myperf').innerHTML = mine.length
    ? `<table><tr><th>${t('thWorker')}</th><th>${t('thRuns')}</th><th>${t('thRate')}</th></tr>` +
      mine.map(w => {
        const rate = w.runs ? Math.round(100 * w.success / w.runs) + '%' : '—';
        return `<tr><td>${wname(w)}</td><td>${w.runs}</td><td>${rate} / ${Math.round(w.claimed_success_rate*100)}%</td></tr>`;
      }).join('') + '</table>'
    : `<div class="empty">${t('noMine')}</div>`;
}
async function doAuth(kind){
  const r = await fetch('/api/auth/' + kind, {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({username:u.value, password:p.value})});
  const d = await r.json(); if(!r.ok){ alert(d.detail || t('failSubmit')); return; }
  p.value=''; loadMe(); loadAssets();
}
async function logout(){ await fetch('/api/auth/logout', {method:'POST'}); loadMe(); }

let WORKERS = [];
async function fillWorkers(){
  const sel = document.getElementById('worker'), tsel = document.getElementById('ttags');
  const curTag = tsel.value;
  sel.innerHTML = '';
  const auto = document.createElement('option'); auto.value='auto'; auto.textContent=t('autoOpt'); sel.appendChild(auto);
  WORKERS = await (await fetch('/api/workers')).json();
  WORKERS.forEach(w=>{ const o=document.createElement('option'); o.value=w.worker_id;
    o.textContent=`${wname(w)} · ${money(w.price)}${w.verified ? '' : ' · ' + t('unverified')}`; sel.appendChild(o); });
  // 任务类型 = 已验收工人的能力标签：自动派单只在这些工人里选
  const tags = [...new Set(WORKERS.filter(w=>w.verified).flatMap(w=>w.capabilities))].sort();
  tsel.innerHTML = tags.map(x=>`<option value="${x}">${x}</option>`).join('') || `<option value="">—</option>`;
  if (tags.includes(curTag)) tsel.value = curTag;
}

function toggleType(){
  const isWorker = document.getElementById('atype').value === 'worker';
  document.querySelectorAll('.workeronly').forEach(el => el.style.display = isWorker ? '' : 'none');
}

async function uploadAsset(){
  const r = await fetch('/api/assets/upload',{method:'POST',headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      asset_type: atype.value, worker_id: aid.value.trim(), display_name: aname.value, description: adesc.value,
      capabilities: acaps.value, price_coins: parseFloat(aprice.value)||1, timeout_s: parseInt(atimeout.value)||60,
      requires_model: amodel.value, claimed_success_percent: parseFloat(aclaim.value)||50, code: acode.value})});
  const d = await r.json(); if(!r.ok){ alert(d.detail || 'upload failed'); return; }
  alert(t('uploadOk') + (d.worker_id || d.id)); fillWorkers(); loadAssets();
}

async function loadAssets(){
  const d = await (await fetch('/api/assets')).json();
  document.getElementById('regworkers').innerHTML = d.workers.map(w =>
    `<span class="pill">${wname(w)} · ${money(w.price)}${w.verified ? '' : ' · ' + t('unverified')}${w.mine ? ' ★' : ''}</span>`).join(' ') ||
    `<div class="empty">—</div>`;
  document.getElementById('regassets').innerHTML = d.registry.length
    ? d.registry.map(a => `<span class="pill">${a.type.toUpperCase()} · ${a.name}</span>`).join(' ')
    : `<div class="empty">—</div>`;
}

function renderSteps(finalOk){
  const steps = t('flow');
  let html = '';
  steps.forEach((s, i) => {
    const cls = i === steps.length - 1 ? (finalOk ? 'done' : 'bad') : 'done';
    html += `<div class="st ${cls}"><span class="dot">${i + 1}</span>${s}</div>`;
    if (i < steps.length - 1) html += '<span class="bar"></span>';
  });
  document.getElementById('stepsbox').style.display = 'flex';
  document.getElementById('stepsbox').innerHTML = html;
}

async function go(){
  const out=document.getElementById('out'), b=document.getElementById('goBtn');
  const wid=document.getElementById('worker').value, tag=document.getElementById('ttags').value;
  if(wid==='auto' && !tag){ alert(t('errNoTags')); return; }
  b.disabled=true; out.textContent=t('running');
  document.getElementById('stepsbox').style.display='none';
  const r=await fetch('/api/tasks',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({goal:document.getElementById('goal').value,
      content:document.getElementById('content').value,
      worker_id:wid, tags: wid==='auto' ? [tag] : []})});
  const d=await r.json(); b.disabled=false;
  if(!r.ok){ out.textContent=(d.detail||t('failSubmit')); return; }
  const finalOk = d.state==='SETTLED';
  renderSteps(finalOk);
  out.innerHTML=(finalOk?'<span class="badge ok">'+OKICON+' '+t('stateSettled')+'</span>'
      :'<span class="badge bad">'+NOICON+' '+t('stateRefunded')+'</span>')
    +`\\n${t('kTask')}: ${d.task_id}   ${t('kWorker')}: ${d.worker_id}   ${t('kEscrow')}: ${money(d.budget)}   ${t('kBal')}: ${money(d.balance)}`
    +`\\n${t('verify')}: `+JSON.stringify(d.verify,null,2)
    +(d.error?`\\n${t('error')}: ${d.error}`
      :`\\n${t('output')}:\\n`+(typeof d.output==='string'?d.output:JSON.stringify(d.output,null,2)));
  loadMe();
}
applyI18n(); loadMe(); fillWorkers(); loadAssets(); toggleType();
document.getElementById('out').textContent = t('waiting');
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE


from fastapi.staticfiles import StaticFiles  # noqa: E402

_brand_dir = Path(__file__).resolve().parent.parent / "brand"
app.mount("/brand", StaticFiles(directory=str(_brand_dir)), name="brand")
