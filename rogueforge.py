#!/usr/bin/env python3
"""RogueForge 2.8.1 — single-file Docker/Podman Compose operations runtime."""
from __future__ import annotations

import base64, hashlib, hmac, json, mimetypes, os, re, secrets, socket, subprocess, sys, threading, time, urllib.error, urllib.request
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, unquote, urlencode, urlparse

VERSION="2.8.1"
API_VERSION="2"; STATE_SCHEMA_VERSION=1
PORT=int(os.environ.get("ROGUEFORGE_PORT","7810")); BIND=os.environ.get("ROGUEFORGE_BIND","127.0.0.1")
MEDIA_ROOT=Path(os.environ.get("ROGUEFORGE_MEDIA_ROOT","/opt/media-server")).resolve()
COMPOSE_ROOT=Path(os.environ.get("ROGUEFORGE_COMPOSE_ROOT",os.environ.get("ROGUEFORGE_STACKS_DIR",str(MEDIA_ROOT)))).resolve()
ENV_ROOT=Path(os.environ.get("ROGUEFORGE_ENV_ROOT",str(COMPOSE_ROOT))).resolve()
# STACKS_DIR remains as a compatibility alias for older UI/API code.
STACKS_DIR=COMPOSE_ROOT
STATIC_DIR=Path(os.environ.get("ROGUEFORGE_STATIC_DIR",Path(__file__).with_name("static"))).resolve()
ENGINE=os.environ.get("ROGUEFORGE_ENGINE","auto").strip().lower(); SOCKET_PATH=os.environ.get("ROGUEFORGE_SOCKET","").strip(); PODMAN_REMOTE=os.environ.get("ROGUEFORGE_PODMAN_REMOTE","").strip().lower() in ("1","true","yes")
PUBLIC_URL=os.environ.get("ROGUEFORGE_PUBLIC_URL","").strip(); ICONS_DIR=Path(os.environ.get("ROGUEFORGE_ICONS_DIR","/opt/media-server/roguedashboard/app/static/icons")).resolve(); AUTH_FILE=Path(os.environ.get("ROGUEFORGE_AUTH_FILE",Path(__file__).with_name("data")/"auth.json")).resolve(); SESSIONS_FILE=Path(os.environ.get("ROGUEFORGE_SESSIONS_FILE",Path(__file__).with_name("data")/"sessions.json")).resolve()
SELF_STACK=os.environ.get("ROGUEFORGE_SELF_STACK","rogueforge").strip(); SESSION_TTL=int(os.environ.get("ROGUEFORGE_SESSION_TTL","43200")); REMEMBER_TTL=int(os.environ.get("ROGUEFORGE_REMEMBER_TTL","2592000")); DEMO_MODE=os.environ.get("ROGUEFORGE_DEMO","").strip().lower() in ("1","true","yes")
SCAN_DEPTH=max(1,min(12,int(os.environ.get("ROGUEFORGE_SCAN_DEPTH","4")))); CACHE_SECONDS=max(2,min(300,int(os.environ.get("ROGUEFORGE_DISCOVERY_CACHE","10"))))
COMPOSE_NAMES=("podman-compose.yaml","compose.podman.yaml","docker-compose.yaml","docker-compose.yml","compose.yaml","compose.yml")
EXCLUDED_DIRS={".git",".cache","node_modules","__pycache__","backup","backups","update-backups","rogueforge-update-backups"}; MAX_BODY=2_000_000; LOGIN_WINDOW=300; LOGIN_LIMIT=8
_sessions={}; _sessions_persisted=0.0; _sessions_lock=threading.Lock(); _login_attempts={}; _login_lock=threading.Lock(); _runtime=None; _discovery_cache={"time":0.0,"records":[],"aliases":{},"by_dir":{}}
_terminal_sessions={}; _terminal_lock=threading.Lock()
TERMINAL_TTL=max(60,min(7200,int(os.environ.get("ROGUEFORGE_TERMINAL_TTL","1800"))))
TERMINAL_MAX_LIFETIME=max(300,min(28800,int(os.environ.get("ROGUEFORGE_TERMINAL_MAX_LIFETIME","7200"))))
MAX_TERMINAL_SESSIONS=max(1,min(16,int(os.environ.get("ROGUEFORGE_MAX_TERMINALS","4"))))
TERMINAL_CLOSED_GRACE=60; MAX_TERMINAL_CHUNKS=2500
MAX_LOG_STREAMS=max(1,min(32,int(os.environ.get("ROGUEFORGE_MAX_LOG_STREAMS","6"))))
ENGINE_DETAIL_CONCURRENCY=max(1,min(16,int(os.environ.get("ROGUEFORGE_ENGINE_DETAIL_CONCURRENCY","4"))))
_engine_detail_slots=threading.BoundedSemaphore(ENGINE_DETAIL_CONCURRENCY)
_log_stream_slots=threading.BoundedSemaphore(MAX_LOG_STREAMS)
INVENTORY_CACHE_SECONDS=max(1,min(30,int(os.environ.get("ROGUEFORGE_INVENTORY_CACHE","2"))))
_inventory_cache={"time":0.0,"items":[]}; _inventory_lock=threading.Lock()
DASHBOARD_CACHE_SECONDS=max(1,min(30,int(os.environ.get("ROGUEFORGE_DASHBOARD_CACHE","3"))))
DASHBOARD_STALE_SECONDS=max(DASHBOARD_CACHE_SECONDS,min(120,int(os.environ.get("ROGUEFORGE_DASHBOARD_STALE","30"))))
_dashboard_cache={"time":0.0,"snapshot":None,"refreshing":False};_dashboard_lock=threading.Condition()
# "api" reads the inventory over the engine socket (fast, same for Docker and Podman); "cli" spawns
# `podman --remote ps` first, which costs a client process start per scan. Either falls back to the other.
INVENTORY_SOURCE=os.environ.get("ROGUEFORGE_INVENTORY_SOURCE","api").strip().lower()
_inventory_fetch_lock=threading.Lock()
# Background refresh interval that keeps the dashboard snapshot inside the stale window; 0 disables it.
DASHBOARD_WARM_SECONDS=max(0,min(300,int(os.environ.get("ROGUEFORGE_DASHBOARD_WARM","15"))))
_timing_lock=threading.Lock();_timings={}
def record_timing(name,seconds):
    ms=round(max(0,float(seconds))*1000,2)
    with _timing_lock:
        row=_timings.setdefault(name,{"count":0,"lastMs":0.0,"maxMs":0.0,"totalMs":0.0})
        row["count"]+=1;row["lastMs"]=ms;row["maxMs"]=max(row["maxMs"],ms);row["totalMs"]+=ms
def timing_snapshot():
    with _timing_lock:
        return {k:{"count":v["count"],"lastMs":v["lastMs"],"maxMs":v["maxMs"],"avgMs":round(v["totalMs"]/max(1,v["count"]),2)} for k,v in _timings.items()}
def invalidate_dashboard_cache():
    with _dashboard_lock:
        _dashboard_cache["time"]=0.0
        _dashboard_lock.notify_all()

OPERATIONS_FILE=Path(os.environ.get("ROGUEFORGE_OPERATIONS_FILE",Path(__file__).with_name("data")/"operations.json")).resolve()
_operation_lock=threading.Lock(); _operations={}
# Finished operations kept in the Activity history (running ones are never removed).
MAX_OPERATIONS=max(5,min(500,int(os.environ.get("ROGUEFORGE_OPERATIONS_KEEP","50"))))
OPERATION_PERSIST_INTERVAL=1.0; OPERATION_PERSIST_OUTPUT=32000; _operation_last_persist=0.0
# RogueForge owns lifecycle serialization internally. It deliberately does not depend on,
# remove, or wait on external media-server lock files: those belong to host scripts and
# can be stale after interrupted shell jobs. One mutating operation per stack is enough
# to prevent competing Compose down/up/update sequences from racing each other.
_stack_mutation_guard=threading.Lock(); _stack_mutation_locks={}
def _stack_mutation_lock(name):
    key=str(name).strip().lower()
    with _stack_mutation_guard:return _stack_mutation_locks.setdefault(key,threading.Lock())
OPERATION_TIMEOUT=max(60,min(7200,int(os.environ.get("ROGUEFORGE_OPERATION_TIMEOUT","900"))))
OPERATION_TERMINATE_GRACE=max(2,min(60,int(os.environ.get("ROGUEFORGE_OPERATION_TERMINATE_GRACE","10"))))
LIFECYCLE_VERIFY_TIMEOUT=max(5,min(120,int(os.environ.get("ROGUEFORGE_LIFECYCLE_VERIFY_TIMEOUT","30"))))
LIFECYCLE_VERIFY_INTERVAL=max(.2,min(2.0,float(os.environ.get("ROGUEFORGE_LIFECYCLE_VERIFY_INTERVAL","0.5"))))
LIFECYCLE_STABLE_SAMPLES=max(1,min(5,int(os.environ.get("ROGUEFORGE_LIFECYCLE_STABLE_SAMPLES","2"))))
LOG_TAIL_DEFAULT=max(25,min(1000,int(os.environ.get("ROGUEFORGE_LOG_TAIL","200"))))
def state_contract():
    return {"apiVersion":API_VERSION,"stateSchemaVersion":STATE_SCHEMA_VERSION,"operationsFile":str(OPERATIONS_FILE.name),"backwardCompatibleFrom":"1.9.0"}

def _load_operations():
    global _operations
    try:
        rows=json.loads(OPERATIONS_FILE.read_text(encoding="utf-8"));_operations={str(x["id"]):x for x in rows if isinstance(x,dict) and x.get("id")}
        for x in _operations.values():
            if x.get("status")=="running":x["status"]="interrupted";x["ended"]=time.time()
        _prune_operations_locked(MAX_OPERATIONS)
    except Exception:_operations={}
def _prune_operations_locked(keep):
    """Drop finished operations beyond the newest `keep`; caller holds _operation_lock (or is loading)."""
    finished=sorted((x for x in _operations.values() if x.get("status")!="running"),key=lambda x:x.get("started",0),reverse=True)
    removed=0
    for x in finished[max(0,int(keep)):]:
        _operations.pop(str(x.get("id")),None);removed+=1
    return removed
def _save_operations(force=False):
    global _operation_last_persist
    now=time.monotonic()
    if not force and now-_operation_last_persist<OPERATION_PERSIST_INTERVAL:return
    try:
        OPERATIONS_FILE.parent.mkdir(parents=True,exist_ok=True)
        rows=[]
        for item in sorted(_operations.values(),key=lambda x:x.get("started",0),reverse=True)[:MAX_OPERATIONS]:
            row={k:v for k,v in item.items() if k!="process"}
            if isinstance(row.get("output"),str):row["output"]=row["output"][-OPERATION_PERSIST_OUTPUT:]
            rows.append(row)
        tmp=OPERATIONS_FILE.with_suffix(".tmp");tmp.write_text(json.dumps(rows,indent=2),encoding="utf-8");tmp.replace(OPERATIONS_FILE)
        _operation_last_persist=now
    except Exception:pass

def _op_public(x):
    return {k:v for k,v in x.items() if k!="process"}
def operation_list():
    with _operation_lock:return [_op_public(x) for x in sorted(_operations.values(),key=lambda x:x.get("started",0),reverse=True)[:MAX_OPERATIONS]]
def operation_get(oid):
    with _operation_lock:
        x=_operations.get(oid)
        if not x:raise FileNotFoundError("operation")
        return _op_public(x)
def _op_append(oid,text):
    if not text:return
    with _operation_lock:
        x=_operations.get(oid)
        if x:x["output"]=(x.get("output","")+str(text))[-100000:];_save_operations()
def _op_compose(oid,stack,args,timeout=None):
    timeout=OPERATION_TIMEOUT if timeout is None else max(1,int(timeout))
    with _operation_lock:op=dict(_operations.get(oid) or {})
    # Pin operations to the exact Compose path captured when the operation starts.
    # This prevents a compose down from making subsequent start/restart/update
    # dependent on live container-label discovery.
    d=Path(op.get("directory") or safe_stack(stack)).resolve();cf=Path(op.get("composePath") or compose_file(d)).resolve()
    if not cf.is_file():raise RuntimeError("compose file not found")
    rt=runtime();env=os.environ.copy()
    try:ef=stack_env_path(stack)
    except Exception:ef=d/".env"
    if rt["engine"]=="podman":
        if PODMAN_REMOTE:env=podman_remote_env()
        env["PODMAN_COMPOSE_WARNING_LOGS"]="false";env["PODMAN_COMPOSE_IN_POD"]="false"
        if ef.is_file():
            for line in ef.read_text(encoding="utf-8",errors="replace").splitlines():
                line=line.strip()
                if not line or line.startswith("#") or "=" not in line:continue
                key,value=line.split("=",1);key=key.strip()
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$",key):
                    value=value.strip()
                    if len(value)>=2 and value[0]==value[-1] and value[0] in ("'",'"'):value=value[1:-1]
                    env[key]=value
        cmd=[os.environ.get("ROGUEFORGE_PODMAN_COMPOSE","/usr/bin/podman-compose"),"-f",str(cf)]+args
    else:
        env["DOCKER_HOST"]=f"unix://{rt['socket']}";cmd=["/usr/bin/docker","compose"]
        if ef.is_file():cmd += ["--env-file",str(ef)]
        cmd += ["-f",str(cf)]+args
    p=subprocess.Popen(cmd,cwd=d,env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,bufsize=1)
    with _operation_lock:
        x=_operations.get(oid)
        if x:x["process"]=p;x["timeoutSeconds"]=timeout;_save_operations()
    timed_out=threading.Event()
    def expire():
        if p.poll() is not None:return
        timed_out.set()
        with _operation_lock:
            x=_operations.get(oid)
            if x:x["timedOut"]=True;_save_operations()
        _op_append(oid,f"\nTIMEOUT: command exceeded {timeout}s; terminating process.\n")
        try:p.terminate()
        except Exception:pass
    timer=threading.Timer(timeout,expire);timer.daemon=True;timer.start()
    try:
        for line in iter(p.stdout.readline,""):
            _op_append(oid,line)
            with _operation_lock:cancel=bool(_operations.get(oid,{}).get("cancelRequested"))
            if cancel and p.poll() is None:
                try:p.terminate()
                except Exception:pass
        try:rc=p.wait(timeout=OPERATION_TERMINATE_GRACE)
        except subprocess.TimeoutExpired:
            try:p.kill()
            except Exception:pass
            rc=p.wait(timeout=OPERATION_TERMINATE_GRACE)
        with _operation_lock:cancel=bool(_operations.get(oid,{}).get("cancelRequested"))
        if timed_out.is_set():raise TimeoutError(f"operation timed out after {timeout}s")
        if cancel:raise InterruptedError("operation cancelled")
        if rc:raise RuntimeError(f"Compose command failed ({rc})")
    finally:
        timer.cancel()
        with _operation_lock:
            if oid in _operations:_operations[oid].pop("process",None);_save_operations()
def _operation_worker(oid):
    with _operation_lock:x=_operations[oid];scope=x["scope"];target=x["target"];action=x["action"]
    status="failed";failure=None;lock=None
    try:
        if scope!="stack":raise ValueError("unsupported operation scope")
        safe_stack(target);lock=_stack_mutation_lock(target)
        if not lock.acquire(blocking=False):raise PermissionError(f"{target} already has a lifecycle operation in progress")
        before=_stack_running_snapshot(target)
        if action=="update":
            if not before:raise RuntimeError("Update safety check failed: stack has no running containers to preserve")
            if any(not x.get("imageId") for x in before):raise RuntimeError("Update safety check failed: unable to resolve immutable image IDs")
        steps={"start":[["up","-d"]],"stop":[["stop"]],"restart":[["restart"]],"pull":[["pull"]],"recreate":[["up","-d","--force-recreate"]],"update":[["pull"],["up","-d","--force-recreate"]]}[action]
        with _operation_lock:
            x=_operations[oid];x["stepCount"]=len(steps);_save_operations()
        try:
            expected_images={}
            for index,args in enumerate(steps,1):
                with _operation_lock:
                    x=_operations[oid]
                    if x.get("cancelRequested"):raise InterruptedError("operation cancelled")
                    x["stepIndex"]=index;x["currentStep"]=" ".join(args);x["stepStarted"]=time.time();_save_operations()
                _op_append(oid,f"$ compose {' '.join(args)}\n");_op_compose(oid,target,args)
                if action=="update" and args==["pull"]:expected_images=_local_image_ids(before)
            if action=="stop":_verify_stack_stopped(target)
            elif action in ("start","restart","recreate"):
                _verify_stack_running(target,before) if before else _verify_stack_started(target)
            elif action=="update":
                after=_verify_stack_running(target,before);_verify_updated_images(after,expected_images)
            invalidate_inventory();invalidate_resource_cache();_build_registry(force=True)
            status="success"
        except Exception as action_error:
            if action in ("restart","recreate") and before:
                _op_append(oid,f"Recovery: restoring stack after {action} failure\n")
                try:_op_compose(oid,target,["up","-d"]);_verify_stack_running(target,before)
                except Exception as recovery_error:raise RuntimeError(f"{action} failed: {action_error}; recovery failed: {recovery_error}") from action_error
                raise RuntimeError(f"{action} failed: {action_error}; previous stack state was restored") from action_error
            if action=="update" and before:
                _op_append(oid,"Recovery: restoring previous image references and stack state\n")
                rollback_ok=False
                try:
                    _op_append(oid,_restore_stack_images(before));_op_compose(oid,target,["up","-d","--force-recreate"]);_verify_stack_running(target,before);rollback_ok=True
                except Exception as rollback_error:_op_append(oid,f"Rollback failed: {rollback_error}\n")
                raise RuntimeError(f"Update failed: {action_error}; rollback {'succeeded' if rollback_ok else 'failed'}") from action_error
            raise
    except TimeoutError as e:failure=str(e);_op_append(oid,"ERROR: "+failure+"\n");status="timed_out"
    except InterruptedError as e:failure=str(e);_op_append(oid,failure+"\n");status="cancelled"
    except Exception as e:failure=str(e);_op_append(oid,"ERROR: "+failure+"\n");status="failed"
    finally:
        if lock and lock.locked():lock.release()
    with _operation_lock:
        x=_operations.get(oid)
        if x:
            x["status"]=status;x["ended"]=time.time();x["failureReason"]=failure;x["currentStep"]=None;x["stepStarted"]=None;x.pop("process",None);_save_operations(force=True)
def start_operation(scope,target,action):
    if scope!="stack" or action not in ("start","stop","restart","pull","recreate","update"):raise ValueError("unsupported operation")
    rec=resolve_stack(target);safe_stack(target);d=rec["directory"].resolve();cf=rec["compose"].resolve()
    oid=secrets.token_urlsafe(12);x={"id":oid,"scope":scope,"target":target,"action":action,"directory":str(d),"composePath":str(cf),"status":"running","started":time.time(),"ended":None,"output":"","cancelRequested":False,"timedOut":False,"timeoutSeconds":OPERATION_TIMEOUT,"stepIndex":0,"stepCount":0,"currentStep":None,"stepStarted":None,"failureReason":None}
    with _operation_lock:_operations[oid]=x;_prune_operations_locked(MAX_OPERATIONS);_save_operations(force=True)
    threading.Thread(target=_operation_worker,args=(oid,),daemon=True).start();return _op_public(x)
def clear_operations(keep=0):
    """Clear finished operations from the Activity history, keeping the newest `keep`."""
    keep=max(0,min(MAX_OPERATIONS,int(keep)))
    with _operation_lock:
        removed=_prune_operations_locked(keep);_save_operations(force=True)
    return {"removed":removed,"kept":keep,"operations":operation_list()}
def cancel_operation(oid):
    with _operation_lock:
        x=_operations.get(oid)
        if not x:raise FileNotFoundError("operation")
        if x.get("status")!="running":return _op_public(x)
        x["cancelRequested"]=True;p=x.get("process");_save_operations()
    if p and p.poll() is None:
        try:p.terminate()
        except Exception:pass
    return operation_get(oid)
_load_operations()

def _unb64(v): return base64.urlsafe_b64decode(v+"="*(-len(v)%4))
def load_auth():
    try:
        d=json.loads(AUTH_FILE.read_text(encoding="utf-8")); return d if all(d.get(k) for k in ("username","salt","passwordHash")) else None
    except Exception: return None
def auth_diagnostics():
    a=load_auth(); return {"path":str(AUTH_FILE),"exists":AUTH_FILE.is_file(),"readable":os.access(AUTH_FILE,os.R_OK) if AUTH_FILE.exists() else False,"valid":bool(a),"username":a.get("username") if a else None}
def verify_password(password,auth):
    try: return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256",str(password).encode(),_unb64(auth["salt"]),int(auth.get("iterations",600000))),_unb64(auth["passwordHash"]))
    except Exception: return False
# Sign-ins survive a restart or update: sessions are kept on disk, keyed by a hash of the cookie token.
def _session_key(token): return hashlib.sha256(str(token).encode()).hexdigest()
def _auth_stamp(auth): return hashlib.sha256((str(auth.get("salt"))+str(auth.get("passwordHash"))).encode()).hexdigest()[:24]  # changes when the password is reset, which ends every session
def _save_sessions():
    global _sessions_persisted
    try:
        with _sessions_lock:
            now=time.time(); rows={k:v for k,v in list(_sessions.items()) if v["expires"]>now}
            SESSIONS_FILE.parent.mkdir(parents=True,exist_ok=True)
            tmp=SESSIONS_FILE.with_suffix(".tmp"); tmp.write_text(json.dumps(rows),encoding="utf-8")
            try: os.chmod(tmp,0o600)
            except OSError: pass
            tmp.replace(SESSIONS_FILE); _sessions_persisted=now
    except Exception: pass
def _load_sessions():
    try:
        rows=json.loads(SESSIONS_FILE.read_text(encoding="utf-8")); now=time.time()
        for k,v in rows.items():
            if isinstance(v,dict) and v.get("user") and v.get("csrf") and float(v.get("expires",0))>now:
                _sessions[str(k)]={"user":str(v["user"]),"csrf":str(v["csrf"]),"expires":float(v["expires"]),"ttl":int(v.get("ttl") or SESSION_TTL),"stamp":str(v.get("stamp",""))}
    except Exception: pass
def make_session(auth,remember=False):
    token=secrets.token_urlsafe(32); ttl=REMEMBER_TTL if remember else SESSION_TTL
    session={"user":auth["username"],"csrf":secrets.token_urlsafe(24),"expires":time.time()+ttl,"ttl":ttl,"stamp":_auth_stamp(auth)}; _sessions[_session_key(token)]=session; _save_sessions(); return token,session
def read_session(token,auth):
    key=_session_key(token); s=_sessions.get(key); now=time.time()
    if not s or s["expires"]<now or s["user"]!=auth["username"] or s.get("stamp")!=_auth_stamp(auth): _sessions.pop(key,None); return None
    s["expires"]=now+s.get("ttl",SESSION_TTL)
    if now-_sessions_persisted>300: _save_sessions()
    return s
def end_session(token):
    if _sessions.pop(_session_key(token),None) is not None: _save_sessions()
_load_sessions()
def cookie_value(header,name):
    # Not http.cookies.SimpleCookie: it silently drops every cookie after one it cannot parse, so an
    # unrelated cookie set by another site on the same domain (common on phones) hid the sign-in.
    for part in str(header or "").split(";"):
        key,sep,value=part.partition("=")
        if sep and key.strip()==name:return value.strip().strip('"')
    return ""
def login_allowed(client,success=None):
    now=time.time()
    with _login_lock:
        recent=[t for t in _login_attempts.get(client,[]) if now-t<LOGIN_WINDOW]
        if success is True: _login_attempts.pop(client,None); return True
        if success is False: recent.append(now); _login_attempts[client]=recent
        return len(recent)<LOGIN_LIMIT

class UnixHTTPConnection(HTTPConnection):
    def __init__(self,path): super().__init__("localhost",timeout=5); self.path=path
    def connect(self): self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); self.sock.settimeout(self.timeout); self.sock.connect(self.path)
def request_socket(sock,method,path,body=None,maximum=5_000_000):
    c=UnixHTTPConnection(sock)
    try:
        c.request(method,path,body=body,headers={"Accept":"application/json"}); r=c.getresponse(); raw=r.read(maximum)
        if r.status>=400: raise RuntimeError(f"engine HTTP {r.status}: {raw[:500].decode(errors='replace')}")
        if not raw:return None
        return json.loads(raw) if "json" in r.getheader("content-type","") or raw[:1] in (b"{",b"[") else raw.decode(errors="replace")
    finally:c.close()
def runtime():
    global _runtime
    if _runtime:return _runtime
    if DEMO_MODE:_runtime={"engine":"demo","socket":"simulated","version":"demo","apiVersion":"demo","context":"demo"};return _runtime
    errors=[]
    for path in list(dict.fromkeys(([SOCKET_PATH] if SOCKET_PATH else [])+["/run/podman/podman.sock","/var/run/docker.sock"])):
        if not Path(path).exists():errors.append(f"missing {path}");continue
        try:
            d=request_socket(path,"GET","/version",maximum=200000) or {}; blob=json.dumps(d).lower(); kind="podman" if "podman" in blob or "libpod" in blob else "docker"
            if ENGINE not in ("auto",kind):continue
            _runtime={"engine":kind,"socket":path,"version":str(d.get("Version") or d.get("version") or "unknown"),"apiVersion":str(d.get("ApiVersion") or d.get("APIVersion") or "unknown"),"context":"remote socket" if kind=="podman" and PODMAN_REMOTE else "socket"}; return _runtime
        except Exception as e:errors.append(f"{path}: {e}")
    raise RuntimeError("No matching Docker/Podman API socket detected ("+"; ".join(errors)+")")
def request_engine(method,path,body=None,maximum=5_000_000):return request_socket(runtime()["socket"],method,path,body,maximum)
def podman_remote_env():
    e=os.environ.copy(); u=f"unix://{runtime()['socket']}"; e["CONTAINER_HOST"]=u;e["DOCKER_HOST"]=u;return e
def podman_remote_command(args,timeout=60):
    p=subprocess.run([os.environ.get("ROGUEFORGE_PODMAN","/usr/bin/podman"),"--remote","--url",f"unix://{runtime()['socket']}"]+args,text=True,capture_output=True,timeout=timeout)
    if p.returncode:raise RuntimeError((p.stdout+p.stderr)[-20000:] or "Remote Podman command failed")
    return p.stdout
def engine_cli(args,timeout=900):
    if runtime()["engine"]=="podman":return podman_remote_command(args,timeout)
    e=os.environ.copy();e["DOCKER_HOST"]=f"unix://{runtime()['socket']}";p=subprocess.run(["/usr/bin/docker"]+args,env=e,text=True,capture_output=True,timeout=timeout);o=(p.stdout+p.stderr)[-100000:]
    if p.returncode:raise RuntimeError(o or "Docker command failed")
    return o

def _load_containers_cli():
    d=json.loads(podman_remote_command(["ps","-a","--format","json"],30) or "[]")
    if not isinstance(d,list):raise RuntimeError("remote Podman inventory returned a non-list response")
    return d
def _load_containers_uncached():
    if DEMO_MODE:return []
    cli=runtime()["engine"]=="podman" and PODMAN_REMOTE
    if cli and INVENTORY_SOURCE=="cli":
        try:return _load_containers_cli()
        except Exception as e:sys.stderr.write(f"remote Podman inventory failed; API fallback: {e}\n")
    try:return _load_containers_api()
    except Exception as e:
        if not cli or INVENTORY_SOURCE=="cli":raise
        sys.stderr.write(f"engine API inventory failed; remote Podman fallback: {e}\n")
        return _load_containers_cli()
def _load_containers_api():
    eps=["/containers/json?all=1"]
    if runtime()["engine"]=="podman":
        v=runtime()["version"].split("-")[0];a=runtime()["apiVersion"];eps=[f"/v{v}/libpod/containers/json?all=true",f"/v{a}/libpod/containers/json?all=true","/libpod/containers/json?all=true"]+eps
    errors=[]
    for ep in eps:
        try:
            d=request_engine("GET",ep)
            if d is not None:return d
        except Exception as e:errors.append(str(e))
    raise RuntimeError("Unable to list containers: "+"; ".join(errors))
def _inventory_cached():
    with _inventory_lock:
        if _inventory_cache["items"] and time.monotonic()-_inventory_cache["time"]<INVENTORY_CACHE_SECONDS:
            return list(_inventory_cache["items"])
    return None
def load_containers(force=False):
    if not force and (cached:=_inventory_cached()) is not None:return cached
    # Single flight: concurrent callers share one engine query. The cache is stamped when the
    # query finishes, so a slow engine no longer expires the entry before it is ever reused.
    with _inventory_fetch_lock:
        if not force and (cached:=_inventory_cached()) is not None:return cached
        started=time.monotonic();items=list(_load_containers_uncached() or []);record_timing("containerInventory",time.monotonic()-started)
        with _inventory_lock:
            _inventory_cache["time"]=time.monotonic();_inventory_cache["items"]=items
    return list(items)
def invalidate_inventory():
    with _inventory_lock:_inventory_cache["time"]=0.0;_inventory_cache["items"]=[]
    invalidate_resource_cache();invalidate_dashboard_cache()
def _raw_container(cid):
    for x in load_containers() or []:
        actual=str(x.get("Id") or x.get("ID") or x.get("id") or "")
        if actual.lower().startswith(cid.lower()):return x
    raise FileNotFoundError("container")
def _container_meta(cid):
    x=_raw_container(cid); labels=x.get("Labels") or x.get("labels") or {}; labels=labels if isinstance(labels,dict) else {}; names=x.get("Names") or x.get("names") or []; names=[names] if isinstance(names,str) else names
    name=names[0].lstrip("/") if names else str(x.get("Name") or x.get("name") or "unnamed"); project=labels.get("com.docker.compose.project") or labels.get("io.podman.compose.project") or "standalone"; service=labels.get("com.docker.compose.service") or labels.get("io.podman.compose.service") or ""; image=x.get("Image") or x.get("ImageName") or x.get("image") or "unknown"; fid=str(x.get("Id") or x.get("ID") or x.get("id") or cid)
    meta={"id":fid,"shortId":fid[:12],"name":name,"image":image,"project":str(project),"service":str(service),"composeManaged":bool(service and project!="standalone"),"selfProtected":name==SELF_STACK or str(project)==SELF_STACK,"labels":labels}
    try:
        rec=resolve_stack(str(project)) if project!="standalone" else None
        if rec:meta.update(project=rec["key"],projectDisplay=rec.get("project") or rec["directory"].name,composePath=str(rec["compose"]),composeManaged=bool(service),discoverySource=rec["source"])
    except Exception:pass
    return meta
def containers(inventory=None,registry=None):
    # Use one immutable runtime inventory snapshot for the whole response. The older
    # implementation called load_containers() again from _container_meta() for every
    # container, producing N+1 remote Podman calls and proxy/browser timeouts.
    inventory=list(inventory if inventory is not None else (load_containers() or []))
    registry=registry or _build_registry()
    result=[]
    for x in inventory:
        try:
            fid=str(x.get("Id") or x.get("ID") or x.get("id") or "")
            labels=x.get("Labels") or x.get("labels") or {}; labels=labels if isinstance(labels,dict) else {}
            names=x.get("Names") or x.get("names") or []; names=[names] if isinstance(names,str) else names
            name=names[0].lstrip("/") if names else str(x.get("Name") or x.get("name") or "unnamed")
            project=str(labels.get("com.docker.compose.project") or labels.get("io.podman.compose.project") or "standalone")
            service=str(labels.get("com.docker.compose.service") or labels.get("io.podman.compose.service") or "")
            image=x.get("Image") or x.get("ImageName") or x.get("image") or "unknown"
            rec=None
            if project!="standalone":rec=registry["aliases"].get(project) or registry["aliases"].get(_norm(project))
            project_key=rec["key"] if rec else project
            state=str(x.get("State") or x.get("state") or "unknown").lower()
            result.append({"id":fid[:12],"name":name,"image":image,"imageId":x.get("ImageID") or x.get("ImageId") or x.get("imageID") or x.get("image_id"),"state":state,"status":x.get("Status") or x.get("status") or state,"ports":x.get("Ports") or x.get("ports") or [],"project":project_key,"service":service or None,"composeManaged":bool(service and project!="standalone"),"selfProtected":name==SELF_STACK or project==SELF_STACK})
        except Exception as e:sys.stderr.write(f"container inventory row skipped: {e}\n")
    return sorted(result,key=lambda i:(i["state"]!="running",i["name"].lower()))

def _inside_root(p):
    try:p.resolve().relative_to(STACKS_DIR);return True
    except ValueError:return False
def _norm(v):return (re.sub(r"[^A-Za-z0-9._-]+","--",str(v).strip().strip("/"))[:127] or "stack")
def _compose_basic(d):
    for n in COMPOSE_NAMES:
        p=d/n
        if p.is_file():return p
    return None
def _label_compose(labels):
    for k in ("com.docker.compose.project.config_files","io.podman.compose.project.config_files","com.docker.compose.project.config_file","io.podman.compose.project.config_file"):
        for item in str(labels.get(k) or "").split(","):
            if item.strip():
                p=Path(item.strip()).resolve()
                if p.is_file() and _inside_root(p):return p
    return None
def _label_workdir(labels):
    for k in ("com.docker.compose.project.working_dir","io.podman.compose.project.working_dir","com.docker.compose.project.working-directory"):
        if labels.get(k):
            p=Path(str(labels[k])).resolve()
            if p.is_dir() and _inside_root(p):return p
    return None
def _build_registry(force=False):
    now=time.time()
    if not force and now-_discovery_cache["time"]<CACHE_SECONDS:return _discovery_cache
    records={}
    def add(directory,compose,project=None,source="scan"):
        directory=directory.resolve();compose=compose.resolve()
        if not _inside_root(directory) or not compose.is_file():return
        k=str(directory); rel=directory.relative_to(STACKS_DIR); cur=records.get(k)
        if cur:
            if project and not cur.get("project"):cur["project"]=project
            if source=="labels":cur["source"]="labels"
            return
        records[k]={"key":_norm(str(rel) if str(rel)!="." else directory.name),"directory":directory,"compose":compose,"project":project or None,"source":source,"relativePath":str(rel)}
    try:
        for x in load_containers() or []:
            labels=x.get("Labels") or x.get("labels") or {}; labels=labels if isinstance(labels,dict) else {}; project=labels.get("com.docker.compose.project") or labels.get("io.podman.compose.project"); cf=_label_compose(labels); wd=_label_workdir(labels)
            if cf:add(cf.parent,cf,str(project) if project else None,"labels")
            elif wd:
                c=_compose_basic(wd)
                if c:add(wd,c,str(project) if project else None,"labels")
    except Exception:pass
    if STACKS_DIR.is_dir():
        for cur,dirs,files in os.walk(STACKS_DIR):
            p=Path(cur); depth=len(p.relative_to(STACKS_DIR).parts); dirs[:]=[d for d in dirs if not d.startswith(".") and d.lower() not in EXCLUDED_DIRS];
            if depth>=SCAN_DEPTH:dirs[:]=[]
            for n in COMPOSE_NAMES:
                if n in files:add(p,p/n);break
    # Active Compose labels are authoritative. A recursive scan may discover old,
    # alternate or backup Compose definitions for the same project; suppress those
    # duplicates while retaining genuinely stopped projects that have no active label.
    labelled_projects={str(r.get("project")) for r in records.values() if r.get("source")=="labels" and r.get("project")}
    labelled_dirs={str(r["directory"]) for r in records.values() if r.get("source")=="labels"}
    items=[]
    seen_scan_projects=set()
    for r in records.values():
        if r.get("source")=="labels":items.append(r);continue
        inferred=_norm(r["directory"].name)
        if inferred in {_norm(x) for x in labelled_projects}:continue
        if str(r["directory"]) in labelled_dirs:continue
        if inferred in seen_scan_projects:continue
        seen_scan_projects.add(inferred);items.append(r)
    used=set()
    for r in items:
        base=_norm(r.get("project") or r["key"]); key=base; i=2
        while key in used:key=f"{base}-{i}"[:127];i+=1
        r["key"]=key;used.add(key)
    aliases={};by_dir={}
    for r in items:
        by_dir[str(r["directory"])]=r
        for a in (r["key"],r.get("project"),r["directory"].name,r["relativePath"]):
            if a:aliases.setdefault(str(a),r)
    _discovery_cache.update(time=now,records=items,aliases=aliases,by_dir=by_dir);return _discovery_cache
def resolve_stack(value):
    reg=_build_registry(); r=reg["aliases"].get(str(value)) or reg["aliases"].get(_norm(value))
    if not r:raise FileNotFoundError(str(value))
    return r
def safe_stack(value,allow_self=False):
    r=resolve_stack(value); ids={r["key"],r.get("project"),r["directory"].name}
    if SELF_STACK in ids and not allow_self:raise PermissionError("RogueForge cannot manage its own Compose project from inside itself")
    return r["directory"]
def compose_file(directory):return _build_registry()["by_dir"].get(str(directory.resolve()),{}).get("compose") or _compose_basic(directory)
def discover_stacks():
    reg=_build_registry(); members={}
    # Registry construction performs one inventory request. containers() then performs
    # one additional snapshot only, rather than one request per container.
    for c in containers(registry=reg):members.setdefault(c.get("project","standalone"),[]).append(c)
    out=[]
    for r in sorted(reg["records"],key=lambda x:x["key"].lower()):
        g=members.get(r["key"],[]); running=sum(x["state"]=="running" for x in g); ids={r["key"],r.get("project"),r["directory"].name}
        out.append({"name":r["key"],"displayName":r.get("project") or r["directory"].name,"composeFile":r["compose"].name,"relativePath":r["relativePath"],"discoverySource":r["source"],"hasEnv":(r["directory"]/".env").is_file(),"engineHint":"podman" if "podman" in r["compose"].name else ("docker" if "docker" in r["compose"].name else "portable"),"services":len(g),"running":running,"state":"running" if g and running==len(g) else ("partial" if running else "stopped"),"managed":SELF_STACK not in ids})
    return out
def discovery_diagnostics():
    r=_build_registry(force=True);return {"scanDepth":SCAN_DEPTH,"cacheSeconds":CACHE_SECONDS,"stacksRoot":str(STACKS_DIR),"discovered":len(r["records"]),"stacks":[{"key":x["key"],"project":x.get("project"),"directory":str(x["directory"]),"compose":str(x["compose"]),"source":x["source"]} for x in r["records"]]}

def compose_command(stack,args):
    d=safe_stack(stack);cf=compose_file(d)
    if not cf:raise RuntimeError("compose file not found")
    rt=runtime();env=os.environ.copy();ef=stack_env_path(stack)
    if rt["engine"]=="podman":
        if PODMAN_REMOTE:env=podman_remote_env()
        env["PODMAN_COMPOSE_WARNING_LOGS"]="false";env["PODMAN_COMPOSE_IN_POD"]="false"
        # The bundled Podman client can be older than the host daemon and may reject
        # modern `podman compose --env-file` wrapper flags. Invoke podman-compose
        # directly and inject the stack .env values into its process environment.
        if ef.is_file():
            for line in ef.read_text(encoding="utf-8",errors="replace").splitlines():
                line=line.strip()
                if not line or line.startswith("#") or "=" not in line:continue
                key,value=line.split("=",1);key=key.strip()
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$",key):
                    value=value.strip()
                    if len(value)>=2 and value[0]==value[-1] and value[0] in ("'",'"'):value=value[1:-1]
                    env[key]=value
        cmd=[os.environ.get("ROGUEFORGE_PODMAN_COMPOSE","/usr/bin/podman-compose"),"-f",str(cf)]
    else:
        env["DOCKER_HOST"]=f"unix://{rt['socket']}";cmd=["/usr/bin/docker","compose"]
        if ef.is_file():cmd += ["--env-file",str(ef)]
        cmd += ["-f",str(cf)]
    return d,cmd+args,env
def run_compose(stack,args,timeout=900):
    if args==["config"]:return validate_stack(stack,timeout)
    d,cmd,env=compose_command(stack,args);p=subprocess.run(cmd,cwd=d,env=env,text=True,capture_output=True,timeout=timeout);o=(p.stdout+p.stderr)[-100000:]
    if p.returncode:raise RuntimeError(o or f"Compose command failed ({p.returncode})")
    return o
def validate_stack(name,timeout=60):
    if runtime()["engine"]!="podman":
        d,cmd,env=compose_command(name,["config"])
    else:
        d,cmd,env=compose_command(name,[]);cmd += ["--dry-run","up"]
    p=subprocess.run(cmd,cwd=d,env=env,text=True,capture_output=True,timeout=timeout);o=(p.stdout+p.stderr)[-100000:]
    if p.returncode:raise RuntimeError(o or f"Compose validation failed ({p.returncode})")
    return o
def run_stack_action(stack,action):
    safe_stack(stack);lock=_stack_mutation_lock(stack)
    if not lock.acquire(blocking=False):raise PermissionError(f"{stack} already has a lifecycle operation in progress")
    before=_stack_running_snapshot(stack);out=""
    try:
        if action=="start":
            out=run_compose(stack,["up","-d"]);after=_verify_stack_running(stack,before) if before else _verify_stack_started(stack)
        elif action=="stop":
            out=run_compose(stack,["stop"]);after=[];_verify_stack_stopped(stack)
        elif action=="restart":
            try:
                out=run_compose(stack,["restart"]);after=_verify_stack_running(stack,before) if before else _verify_stack_started(stack)
            except Exception as action_error:
                if not before:raise
                # Native restart is the cheapest path. If the provider cannot recover it,
                # reconcile from Compose without tearing down networks/volumes.
                try:
                    out+=f"\nRestart fallback after: {action_error}\n"+run_compose(stack,["up","-d","--force-recreate"])
                    after=_verify_stack_running(stack,before)
                except Exception as recovery_error:raise RuntimeError(f"restart failed: {action_error}; reconcile failed: {recovery_error}") from action_error
        elif action=="recreate":
            try:
                out=run_compose(stack,["up","-d","--force-recreate"]);after=_verify_stack_running(stack,before) if before else _verify_stack_started(stack)
            except Exception as action_error:
                if before:
                    try:out+="\nRecovery:\n"+run_compose(stack,["up","-d"]);after=_verify_stack_running(stack,before)
                    except Exception as recovery_error:raise RuntimeError(f"recreate failed: {action_error}; recovery failed: {recovery_error}") from action_error
                    raise RuntimeError(f"recreate failed: {action_error}; previous stack state was restored") from action_error
                raise
        elif action=="pull":
            out=run_compose(stack,["pull"]);after=before
        else:raise ValueError("unsupported action")
        invalidate_inventory();invalidate_resource_cache();_discovery_cache["time"]=0.0
        return {"ok":True,"output":out[-100000:],"verified":action!="pull","before":before,"after":after}
    finally:lock.release()

def _stack_running_snapshot(name):
    rec=resolve_stack(name);aliases={str(rec["key"]),str(rec.get("project") or ""),rec["directory"].name};snapshot=[]
    for c in containers():
        if str(c.get("project")) not in aliases or str(c.get("state","")).lower()!="running":continue
        image_id=str(c.get("imageId") or "")
        if not image_id:
            try:image_id=str(inspect_container(c["id"]).get("imageId") or "")
            except Exception:pass
        snapshot.append({"id":c.get("id"),"name":c.get("name"),"image":c.get("image"),"imageId":image_id,"service":c.get("service"),"state":c.get("state"),"status":c.get("status")})
    return snapshot
def _stack_snapshot_ready(rows,required=None):
    current={str(x.get("service") or x.get("name")) for x in rows}
    if required and not required.issubset(current):return False
    for x in rows:
        status=str(x.get("status") or "").lower()
        if "unhealthy" in status:return False
    return bool(rows)
def _verify_stack_started(name,timeout=None):
    timeout=LIFECYCLE_VERIFY_TIMEOUT if timeout is None else timeout
    deadline=time.monotonic()+timeout;last=[];stable=0
    while time.monotonic()<deadline:
        invalidate_inventory();last=_stack_running_snapshot(name)
        stable=stable+1 if _stack_snapshot_ready(last) else 0
        if stable>=LIFECYCLE_STABLE_SAMPLES:return last
        time.sleep(LIFECYCLE_VERIFY_INTERVAL)
    raise RuntimeError("Stack verification failed; no stable running services observed after start")
def _verify_stack_stopped(name,timeout=None):
    timeout=LIFECYCLE_VERIFY_TIMEOUT if timeout is None else timeout
    deadline=time.monotonic()+timeout;last=[];stable=0
    while time.monotonic()<deadline:
        invalidate_inventory();last=_stack_running_snapshot(name)
        stable=stable+1 if not last else 0
        if stable>=LIFECYCLE_STABLE_SAMPLES:return True
        time.sleep(LIFECYCLE_VERIFY_INTERVAL)
    raise RuntimeError(f"Stack verification failed; services still running: {[x.get('service') or x.get('name') for x in last]}")
def _verify_stack_running(name,before,timeout=None):
    timeout=LIFECYCLE_VERIFY_TIMEOUT if timeout is None else timeout
    required={str(x.get("service") or x.get("name")) for x in before}
    deadline=time.monotonic()+timeout;last=[];stable=0
    while time.monotonic()<deadline:
        invalidate_inventory();last=_stack_running_snapshot(name)
        stable=stable+1 if _stack_snapshot_ready(last,required) else 0
        if stable>=LIFECYCLE_STABLE_SAMPLES:return last
        time.sleep(LIFECYCLE_VERIFY_INTERVAL)
    raise RuntimeError(f"Stack verification failed; expected stable services {sorted(required)}, observed {[x.get('service') or x.get('name') for x in last]}")
def _local_image_ids(before):
    result={}
    for x in before:
        ref=str(x.get("image") or "")
        if not ref or ref=="unknown" or ref in result:continue
        try:
            raw=json.loads(engine_cli(["image","inspect",ref],60) or "[]");obj=raw[0] if isinstance(raw,list) and raw else raw
            result[ref]=str(obj.get("Id") or obj.get("ID") or "")
        except Exception:result[ref]=""
    return result
def _verify_updated_images(after,expected):
    mismatches=[]
    for x in after:
        ref=str(x.get("image") or "");want=expected.get(ref);running=str(x.get("imageId") or "")
        if want and running and want!=running:mismatches.append(f"{x.get('service') or x.get('name')}: expected {want[:19]}, running {running[:19]}")
    if mismatches:raise RuntimeError("Update image verification failed: "+"; ".join(mismatches))
    return True

def stack_update_preview(name):
    safe_stack(name);before=_stack_running_snapshot(name);local=_local_image_ids(before)
    services=[]
    for x in before:
        ref=str(x.get("image") or "");running=str(x.get("imageId") or "");tagged=str(local.get(ref) or "")
        services.append({"service":x.get("service") or x.get("name"),"container":x.get("name"),"image":ref,"runningImageId":running,"localImageId":tagged,"localUpdatePending":bool(running and tagged and running!=tagged)})
    return {"stack":name,"runningServices":len(before),"services":services,"localUpdatesPending":sum(1 for x in services if x["localUpdatePending"]),"remoteChecked":False,"note":"Preview does not pull images. Update performs the remote pull, immutable image verification and rollback protection."}

def _restore_stack_images(before):
    output=""
    for old in before:
        image_id=str(old.get("imageId") or "");image_ref=str(old.get("image") or "")
        if image_id and image_ref and image_ref!="unknown":
            output+=engine_cli(["tag",image_id,image_ref],60)+"\n"
    return output
def update_stack(name):
    safe_stack(name);lock=_stack_mutation_lock(name)
    if not lock.acquire(blocking=False):raise PermissionError(f"{name} already has a lifecycle operation in progress")
    try:
        before=_stack_running_snapshot(name)
        if not before:raise RuntimeError("Update safety check failed: stack has no running containers to preserve")
        if any(not x.get("imageId") for x in before):raise RuntimeError("Update safety check failed: unable to resolve the immutable image ID for every running service")
        out=run_compose(name,["pull"]);expected=_local_image_ids(before)
        try:
            # Reconcile in place. This preserves Compose networks/volumes and removes the
            # large down/up failure window while still forcing containers onto pulled images.
            out+="\n"+run_compose(name,["up","-d","--force-recreate"])
            after=_verify_stack_running(name,before);_verify_updated_images(after,expected)
            invalidate_inventory();invalidate_resource_cache();_discovery_cache["time"]=0.0
            return {"ok":True,"output":out[-100000:],"verified":True,"imageVerified":True,"rollbackAttempted":False,"before":before,"after":after}
        except Exception as update_error:
            rollback_output="";rollback_ok=False;restored=[]
            try:
                rollback_output+=_restore_stack_images(before)
                rollback_output+=run_compose(name,["up","-d","--force-recreate"])
                restored=_verify_stack_running(name,before);rollback_ok=True
            except Exception as rollback_error:
                rollback_output+=f"\nRollback failed: {rollback_error}"
            invalidate_inventory();invalidate_resource_cache();_discovery_cache["time"]=0.0
            e=RuntimeError(f"Update failed: {update_error}. Rollback {'succeeded' if rollback_ok else 'failed'}.")
            e.rollback={"attempted":True,"succeeded":rollback_ok,"output":rollback_output[-100000:],"restored":restored}
            raise e
    finally:lock.release()

def stack_env_path(name):
    d=safe_stack(name)
    try:rel=d.resolve().relative_to(COMPOSE_ROOT)
    except ValueError:rel=Path(d.name)
    return (ENV_ROOT/rel/".env").resolve()
def stack_env(name):
    p=stack_env_path(name);return {"name":".env","path":str(p),"exists":p.is_file(),"content":p.read_text(encoding="utf-8") if p.is_file() else ""}
def _backup_file(source,kind):
    root=Path(os.environ.get("ROGUEFORGE_BACKUP_TMP",os.environ.get("TMPDIR","/tmp")))/"rogueforge"/kind
    root.mkdir(parents=True,exist_ok=True)
    target=root/f"{_norm(source.parent.name)}-{int(time.time()*1000)}-{source.name}.bak"
    target.write_bytes(source.read_bytes());return target
def _atomic_write(path,content):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(f".{path.name}.rogueforge-{os.getpid()}-{int(time.time()*1000)}.tmp")
    try:
        with open(tmp,"w",encoding="utf-8",newline="") as f:
            f.write(content);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
def _transactional_stack_save(name,kind,content):
    if not isinstance(content,str) or len(content.encode())>1_000_000:raise ValueError(f"invalid {kind} content")
    d=safe_stack(name);p=stack_env_path(name) if kind=="env" else compose_file(d)
    if not p:raise FileNotFoundError("compose")
    existed=p.is_file();original=p.read_bytes() if existed else None
    backup=_backup_file(p,f"{kind}-backups") if existed else None
    try:
        _atomic_write(p,content)
        validate_stack(name)
    except Exception:
        if original is not None:
            restore=p.with_name(f".{p.name}.rogueforge-restore-{os.getpid()}-{int(time.time()*1000)}.tmp")
            try:
                restore.write_bytes(original);os.replace(restore,p)
            finally:restore.unlink(missing_ok=True)
        else:p.unlink(missing_ok=True)
        _discovery_cache["time"]=0.0
        raise
    _discovery_cache["time"]=0.0
    return {"ok":True,"backup":str(backup) if backup else None,"validated":True,"atomic":True}
def save_stack_env(name,content):return _transactional_stack_save(name,"env",content)
def save_stack_compose(name,content):return _transactional_stack_save(name,"compose",content)

def inspect_container(cid):
    with _engine_detail_slots:
        m=_container_meta(cid);d=json.loads(engine_cli(["inspect",m["id"]],60) or "[]")
    x=d[0] if isinstance(d,list) and d else d;s=x.get("State") or {};cfg=x.get("Config") or {};hc=x.get("HostConfig") or {};net=x.get("NetworkSettings") or {};rp=hc.get("RestartPolicy") or {};rp={"Name":rp} if isinstance(rp,str) else rp
    return {**{k:m[k] for k in ("id","shortId","name","image","project","service","composeManaged","selfProtected")},"created":x.get("Created"),"status":s.get("Status"),"running":s.get("Running"),"startedAt":s.get("StartedAt"),"finishedAt":s.get("FinishedAt"),"restartCount":x.get("RestartCount",0),"restartPolicy":rp.get("Name") or rp.get("name") or "none","imageId":x.get("Image"),"command":cfg.get("Cmd") or [],"entrypoint":cfg.get("Entrypoint") or [],"mounts":[{"source":a.get("Source"),"destination":a.get("Destination"),"type":a.get("Type"),"rw":a.get("RW")} for a in x.get("Mounts") or []],"networks":list((net.get("Networks") or {}).keys())}
def container_stats():
    try:
        with _engine_detail_slots:raw=engine_cli(["stats","--no-stream","--format","json"],45).strip()
        rows=[]
        if not raw:return {}
        try:
            parsed=json.loads(raw);rows=parsed if isinstance(parsed,list) else [parsed]
        except Exception:
            for line in raw.splitlines():
                try:
                    parsed=json.loads(line);rows.extend(parsed if isinstance(parsed,list) else [parsed])
                except Exception:pass
        result={}
        for r in rows:
            if not isinstance(r,dict):continue
            cid=str(r.get("id") or r.get("ID") or r.get("ContainerID") or r.get("Container") or "")
            name=str(r.get("name") or r.get("Name") or r.get("ContainerName") or "").lstrip("/")
            value={"cpu":r.get("cpu_percent") or r.get("CPUPerc") or r.get("CPU") or r.get("CPU %"),"memory":r.get("mem_usage") or r.get("MemUsage") or r.get("MEM USAGE / LIMIT") or r.get("Memory"),"memoryPercent":r.get("mem_percent") or r.get("MemPerc") or r.get("MEM %"),"network":r.get("net_io") or r.get("NetIO") or r.get("NET I/O"),"block":r.get("block_io") or r.get("BlockIO") or r.get("BLOCK I/O"),"pids":r.get("pids") or r.get("PIDs")}
            if cid:result[cid[:12]]=value
            if name:result[name]=value
        return result
    except Exception as e:
        sys.stderr.write(f"container stats failed: {e}\n");return {}
def image_status(cid,pull=False):
    m=_container_meta(cid);before=inspect_container(cid).get("imageId");output=engine_cli(["pull",m["image"]],900) if pull else ""
    try:d=json.loads(engine_cli(["image","inspect",m["image"]],60) or "[]");x=d[0] if isinstance(d,list) and d else d;current=x.get("Id") or x.get("ID")
    except Exception:current=None
    return {"id":m["id"],"name":m["name"],"image":m["image"],"containerImageId":before,"localImageId":current,"updateAvailable":bool(before and current and before!=current),"checkedByPull":pull,"output":output[-100000:]}
def _mutable(m,action):
    if m["selfProtected"]:raise PermissionError(f"RogueForge cannot {action} its own container from inside itself")
def _container_action_unlocked(cid,action):
    m=_container_meta(cid);_mutable(m,action)
    if action in ("start","stop","restart"):
        engine_cli(([action,"--time","10",m["id"]] if action in ("stop","restart") and runtime()["engine"]=="podman" else [action,m["id"]]),60)
        state=_verify_container_state(m["name"],action!="stop")
        return {"ok":True,"verified":True,"state":state}
    if action=="check-update":return image_status(cid,True)
    if action=="update":
        before=inspect_container(cid).get("imageId")
        pulled=engine_cli(["pull",m["image"]],900)
        try:
            raw=json.loads(engine_cli(["image","inspect",m["image"]],60) or "[]");obj=raw[0] if isinstance(raw,list) and raw else raw;expected=obj.get("Id") or obj.get("ID")
        except Exception:expected=None
        if not m["composeManaged"]:return {"ok":True,"output":pulled,"recreated":False,"message":"Image pulled; standalone container not automatically recreated.","beforeImageId":before,"pulledImageId":expected}
        if expected and before==expected:return {"ok":True,"output":pulled,"recreated":False,"message":"Container is already using the current image.","beforeImageId":before,"pulledImageId":expected,"runningImageId":before,"verified":True}
        if runtime()["engine"]=="podman":
            old_name=m["name"];preserved=f"{old_name}-rogueforge-old-{int(time.time())}"
            engine_cli(["stop","--time","10",m["id"]],60)
            engine_cli(["rename",m["id"],preserved],60)
            try:
                recreated=run_compose(m["project"],["up","-d",m["service"]])
                inspected=json.loads(engine_cli(["inspect",old_name],60) or "[]");obj=inspected[0] if isinstance(inspected,list) and inspected else inspected;running=obj.get("Image")
                if expected and running!=expected:raise RuntimeError(f"Update verification failed: expected image {expected}, running {running}")
                engine_cli(["rm","-f",preserved],60)
                return {"ok":True,"output":(pulled+"\n"+recreated)[-100000:],"recreated":True,"beforeImageId":before,"pulledImageId":expected,"runningImageId":running,"verified":bool(expected and running==expected)}
            except Exception:
                try:engine_cli(["rm","-f",old_name],60)
                except Exception:pass
                try:engine_cli(["rename",preserved,old_name],60);engine_cli(["start",old_name],60)
                except Exception:pass
                raise
        recreated=run_compose(m["project"],["up","-d","--no-deps","--force-recreate",m["service"]])
        try:
            inspected=json.loads(engine_cli(["inspect",m["name"]],60) or "[]");obj=inspected[0] if isinstance(inspected,list) and inspected else inspected;running=obj.get("Image")
        except Exception:running=None
        if expected and running!=expected:raise RuntimeError(f"Update verification failed: expected image {expected}, running {running}")
        return {"ok":True,"output":(pulled+"\n"+recreated)[-100000:],"recreated":True,"beforeImageId":before,"pulledImageId":expected,"runningImageId":running,"verified":bool(expected and running==expected)}
    if action=="recreate":
        if not m["composeManaged"]:raise RuntimeError("Recreate is only available for Compose-managed containers")
        output=run_compose(m["project"],["up","-d","--no-deps","--force-recreate",m["service"]]);state=_verify_container_state(m["name"],True)
        return {"ok":True,"output":output,"verified":True,"state":state}
    if action=="remove":
        return {"ok":True,"output":run_compose(m["project"],["rm","-s","-f",m["service"]],300) if m["composeManaged"] else engine_cli(["rm","-f",m["id"]],300)}
    raise ValueError("unsupported action")
def _verify_container_state(identifier,running,timeout=20):
    deadline=time.monotonic()+timeout;last=None;stable=0
    while time.monotonic()<deadline:
        invalidate_inventory()
        try:
            raw=json.loads(engine_cli(["inspect",str(identifier)],30) or "[]");obj=raw[0] if isinstance(raw,list) and raw else raw
            state=obj.get("State") or {};is_running=bool(state.get("Running")) if isinstance(state,dict) else str(state).lower()=="running"
            last={"name":str(identifier),"running":is_running,"status":state.get("Status") if isinstance(state,dict) else state}
            ok=is_running is bool(running)
        except Exception:
            last=None;ok=not running
        stable=stable+1 if ok else 0
        if stable>=LIFECYCLE_STABLE_SAMPLES:return last or {"name":str(identifier),"running":False,"status":"missing"}
        time.sleep(LIFECYCLE_VERIFY_INTERVAL)
    raise RuntimeError(f"Container verification failed; expected {'running' if running else 'stopped'} state")


def container_action(cid,action):
    m=_container_meta(cid);_mutable(m,action)
    # Compose-managed container actions share the stack lifecycle lock, preventing
    # a service restart/update from racing a stack update. Standalone containers
    # get their own lightweight lock key.
    lock_key=m["project"] if m.get("composeManaged") else f"container:{m['id']}"
    lock=_stack_mutation_lock(lock_key)
    if not lock.acquire(blocking=False):raise PermissionError(f"{m['name']} already has a lifecycle operation in progress")
    try:return _container_action_unlocked(cid,action)
    finally:lock.release()

def bulk_container_action(ids,action):
    if action not in ("start","stop","restart","update","recreate","remove") or not isinstance(ids,list) or not ids or len(ids)>100:raise ValueError("invalid bulk operation")
    results=[]
    for cid in ids:
        try:m=_container_meta(str(cid));r=container_action(str(cid),action);results.append({"id":str(cid),"name":m["name"],"ok":True,"message":r.get("message"),"output":r.get("output","")[-4000:]})
        except Exception as e:results.append({"id":str(cid),"ok":False,"error":str(e)})
    return {"ok":all(x["ok"] for x in results),"action":action,"results":results}
RESOURCE_CACHE_SECONDS=max(2,min(300,int(os.environ.get("ROGUEFORGE_RESOURCE_CACHE","15"))))
_resource_cache={"images":(0.0,[]),"volumes":(0.0,[]),"networks":(0.0,[])}; _resource_lock=threading.Lock()
def invalidate_resource_cache(kind=None):
    with _resource_lock:
        if kind in _resource_cache:_resource_cache[kind]=(0.0,[])
        elif kind is None:
            for key in _resource_cache:_resource_cache[key]=(0.0,[])
def _resource_cached(kind,force,builder):
    now=time.monotonic()
    with _resource_lock:
        stamp,items=_resource_cache[kind]
        if not force and items and now-stamp<RESOURCE_CACHE_SECONDS:return [dict(x) for x in items]
    items=list(builder())
    with _resource_lock:_resource_cache[kind]=(now,items)
    return [dict(x) for x in items]
def _container_resource_snapshot():
    out=[]
    for x in load_containers() or []:
        fid=str(x.get("Id") or x.get("ID") or x.get("id") or "")
        names=x.get("Names") or x.get("names") or [];names=[names] if isinstance(names,str) else names
        name=(names[0].lstrip("/") if names else str(x.get("Name") or x.get("name") or fid[:12] or "unknown"))
        image=str(x.get("Image") or x.get("ImageName") or x.get("image") or "")
        image_id=str(x.get("ImageID") or x.get("ImageId") or x.get("image_id") or x.get("Image") if str(x.get("Image") or "").startswith("sha256:") else "")
        mounts=[]
        raw_mounts=x.get("Mounts") or x.get("mounts") or []
        if isinstance(raw_mounts,dict):raw_mounts=[raw_mounts]
        if isinstance(raw_mounts,str):raw_mounts=[raw_mounts]
        for m in raw_mounts:
            if isinstance(m,dict):
                src=str(m.get("Name") or m.get("Source") or m.get("source") or "")
                typ=str(m.get("Type") or m.get("type") or "")
                dst=str(m.get("Destination") or m.get("destination") or "")
                mounts.append({"source":src,"type":typ,"destination":dst})
            elif isinstance(m,str):mounts.append({"source":m,"type":"","destination":""})
        nets=[]
        raw_nets=x.get("Networks") or x.get("networks") or x.get("NetworkNames") or x.get("networkNames") or []
        if isinstance(raw_nets,str):raw_nets=[n.strip() for n in re.split(r"[,\s]+",raw_nets) if n.strip()]
        if isinstance(raw_nets,dict):raw_nets=list(raw_nets.keys())
        if isinstance(raw_nets,list):nets=[str(n.get("Name") or n.get("name") or "") if isinstance(n,dict) else str(n) for n in raw_nets]
        ns=x.get("NetworkSettings") or x.get("networkSettings") or {}
        if isinstance(ns,dict) and isinstance(ns.get("Networks"),dict):nets.extend(str(n) for n in ns["Networks"].keys())
        out.append({"id":fid[:12],"name":name,"image":image,"imageId":image_id,"mounts":mounts,"networks":sorted(set(n for n in nets if n))})
    return out

def _json_rows(raw):
    raw=(raw or "").strip()
    if not raw:return []
    try:
        parsed=json.loads(raw)
        if isinstance(parsed,list):return parsed
        if isinstance(parsed,dict):return [parsed]
    except Exception:pass
    rows=[]
    for line in raw.splitlines():
        try:
            parsed=json.loads(line)
            rows.extend(parsed if isinstance(parsed,list) else [parsed])
        except Exception:pass
    return [r for r in rows if isinstance(r,dict)]
def resource_images(force=False):
    def build():
        consumers=_container_resource_snapshot();rows=_json_rows(engine_cli(["images","--format","json"],60));out=[]
        for r in rows:
            repo=str(r.get("Repository") or r.get("repository") or r.get("Repo") or "<none>")
            tag=str(r.get("Tag") or r.get("tag") or "<none>")
            rid=str(r.get("Id") or r.get("ID") or r.get("id") or r.get("ImageID") or "")
            names=r.get("Names") or r.get("RepoTags") or []
            if (repo=="<none>" or tag=="<none>") and isinstance(names,list) and names:
                first=str(names[0])
                if ":" in first:repo,tag=first.rsplit(":",1)
                else:repo=first
            ref=f"{repo}:{tag}" if repo!="<none>" and tag!="<none>" else repo
            norm=rid.replace("sha256:","")
            used=[]
            for c in consumers:
                cid=str(c.get("imageId") or "").replace("sha256:","")
                if (norm and cid and (cid==norm or cid.startswith(norm) or norm.startswith(cid))) or (ref and c.get("image")==ref) or (repo!="<none>" and c.get("image")==repo):
                    used.append({"id":c["id"],"name":c["name"]})
            out.append({"id":rid,"shortId":norm[:12],"repository":repo,"tag":tag,"created":r.get("Created") or r.get("CreatedAt") or r.get("created"),"size":r.get("Size") or r.get("size") or r.get("VirtualSize"),"digest":r.get("Digest") or r.get("digest"),"inUse":bool(used),"containerCount":len(used),"containers":used})
        return sorted(out,key=lambda x:(not x["inUse"],x["repository"].lower(),x["tag"].lower()))
    return _resource_cached("images",force,build)
def resource_volumes(force=False):
    def build():
        consumers=_container_resource_snapshot();rows=_json_rows(engine_cli(["volume","ls","--format","json"],60));out=[]
        for r in rows:
            name=str(r.get("Name") or r.get("name") or r.get("VolumeName") or "")
            if not name:continue
            used=[]
            for c in consumers:
                matches=[m for m in c["mounts"] if m.get("source")==name or str(m.get("source") or "").endswith("/"+name)]
                if matches:used.append({"id":c["id"],"name":c["name"],"destinations":sorted(set(m.get("destination") for m in matches if m.get("destination")))})
            out.append({"name":name,"driver":r.get("Driver") or r.get("driver") or "local","scope":r.get("Scope") or r.get("scope") or "local","mountpoint":r.get("Mountpoint") or r.get("mountpoint"),"created":r.get("CreatedAt") or r.get("Created") or r.get("created"),"labels":r.get("Labels") or r.get("labels") or {},"inUse":bool(used),"containerCount":len(used),"containers":used})
        return sorted(out,key=lambda x:(not x["inUse"],x["name"].lower()))
    return _resource_cached("volumes",force,build)
def resource_networks(force=False):
    def build():
        consumers=_container_resource_snapshot();rows=_json_rows(engine_cli(["network","ls","--format","json"],60));out=[]
        for r in rows:
            name=str(r.get("Name") or r.get("name") or "")
            if not name:continue
            rid=str(r.get("Id") or r.get("ID") or r.get("id") or "")
            used=[{"id":c["id"],"name":c["name"]} for c in consumers if name in c["networks"]]
            out.append({"id":rid,"shortId":rid[:12],"name":name,"driver":r.get("Driver") or r.get("driver") or "bridge","scope":r.get("Scope") or r.get("scope") or "local","ipv6":bool(r.get("IPv6") or r.get("ipv6")),"internal":bool(r.get("Internal") or r.get("internal")),"created":r.get("Created") or r.get("CreatedAt") or r.get("created"),"inUse":bool(used),"containerCount":len(used),"containers":used})
        return sorted(out,key=lambda x:(not x["inUse"],x["name"].lower()))
    return _resource_cached("networks",force,build)

# Cleanup of unused images and volumes. The inventory is re-read for every request and only items
# with no container (running or stopped) are touched; engine "rmi"/"volume rm" run without --force,
# so the engine itself refuses anything still referenced.
CLEANUP_MAX_ITEMS=200
_IMAGE_ID_RE=re.compile(r"^[A-Fa-f0-9]{12,64}$")
_VOLUME_NAME_RE=re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
def _image_ref(row):
    repo,tag=str(row.get("repository") or "<none>"),str(row.get("tag") or "<none>")
    return f"{repo}:{tag}" if repo!="<none>" and tag!="<none>" else str(row.get("id") or "").replace("sha256:","")
def _cleanup_report(kind,removed,failed,skipped,reclaimed=0):
    invalidate_inventory()
    return {"ok":not failed,"kind":kind,"removed":removed,"failed":failed,"skipped":skipped,"reclaimedBytes":reclaimed}
def cleanup_images(mode,image_id="",tag=""):
    if mode not in ("one","dangling","unused"):raise ValueError("mode must be one, dangling or unused")
    rows=resource_images(force=True);skipped=[]
    if mode=="one":
        image_id=str(image_id or "").replace("sha256:","")
        if not _IMAGE_ID_RE.fullmatch(image_id):raise ValueError("invalid image id")
        picked=[x for x in rows if str(x.get("id") or "").replace("sha256:","").startswith(image_id) and (not tag or str(x.get("tag"))==tag)]
        if not picked:raise ValueError("image not found")
    elif mode=="dangling":picked=[x for x in rows if x.get("repository")=="<none>" or x.get("tag")=="<none>"]
    else:picked=list(rows)
    targets=[]
    for x in picked:
        if x.get("inUse"):skipped.append({"ref":_image_ref(x),"reason":"in use by a container"})
        else:targets.append(x)
    removed,failed,reclaimed=[],[],0
    for x in targets[:CLEANUP_MAX_ITEMS]:
        ref=_image_ref(x)
        if not ref:continue
        try:
            engine_cli(["rmi",ref],120);removed.append(ref)
            if isinstance(x.get("size"),int):reclaimed+=x["size"]
        except Exception as e:failed.append({"ref":ref,"error":str(e).strip()[-300:]})
    if len(targets)>CLEANUP_MAX_ITEMS:skipped.append({"ref":"","reason":f"{len(targets)-CLEANUP_MAX_ITEMS} more not processed; run again"})
    return _cleanup_report("images",removed,failed,skipped,reclaimed)
def cleanup_volumes(names):
    if not isinstance(names,list) or not names:raise ValueError("names must be a non-empty list")
    if len(names)>CLEANUP_MAX_ITEMS:raise ValueError(f"at most {CLEANUP_MAX_ITEMS} volumes per request")
    by_name={x["name"]:x for x in resource_volumes(force=True)};removed,failed,skipped=[],[],[]
    for raw in names:
        name=str(raw or "")
        if not _VOLUME_NAME_RE.fullmatch(name):skipped.append({"ref":name[:80],"reason":"invalid volume name"});continue
        row=by_name.get(name)
        if not row:skipped.append({"ref":name,"reason":"volume not found"});continue
        if row.get("inUse"):skipped.append({"ref":name,"reason":"mounted by a container"});continue
        try:engine_cli(["volume","rm",name],120);removed.append(name)
        except Exception as e:failed.append({"ref":name,"error":str(e).strip()[-300:]})
    return _cleanup_report("volumes",removed,failed,skipped)

def container_logs(cid,tail=None):
    tail=LOG_TAIL_DEFAULT if tail is None else max(25,min(1000,int(tail)))
    return engine_cli(["logs","--tail",str(tail),"--timestamps",_container_meta(cid)["id"]],30)

def _engine_prefix():
    if runtime()["engine"]=="podman":return [os.environ.get("ROGUEFORGE_PODMAN","/usr/bin/podman"),"--remote","--url",f"unix://{runtime()['socket']}"],os.environ.copy()
    e=os.environ.copy();e["DOCKER_HOST"]=f"unix://{runtime()['socket']}";return ["/usr/bin/docker"],e
def _popen_engine(args,stdin=False):
    pre,e=_engine_prefix();return subprocess.Popen(pre+args,env=e,stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
def _cleanup_terminals():
    now=time.time();stale=[]
    with _terminal_lock:
        for t,s in _terminal_sessions.items():
            if now-s["lastAccess"]>TERMINAL_TTL or now-s["created"]>TERMINAL_MAX_LIFETIME or (s.get("closed") and now-s["lastAccess"]>TERMINAL_CLOSED_GRACE):stale.append(t)
    for t in stale:close_terminal(t)
def _terminal_reader(token):
    s=_terminal_sessions.get(token)
    if not s:return
    p=s["process"]
    try:
        for line in iter(p.stdout.readline,""):
            with _terminal_lock:
                c=_terminal_sessions.get(token)
                if not c:break
                c["chunks"].append(line)
                if len(c["chunks"])>MAX_TERMINAL_CHUNKS:trim=len(c["chunks"])-MAX_TERMINAL_CHUNKS;del c["chunks"][:trim];c["baseCursor"]+=trim
    finally:
        with _terminal_lock:
            c=_terminal_sessions.get(token)
            if c:c["closed"]=True;c["exitCode"]=p.poll()
def start_terminal(cid):
    _cleanup_terminals()
    with _terminal_lock:
        active=sum(1 for s in _terminal_sessions.values() if not s.get("closed"))
        if active>=MAX_TERMINAL_SESSIONS:raise RuntimeError(f"Terminal session limit reached ({MAX_TERMINAL_SESSIONS})")
    m=_container_meta(cid);ins=inspect_container(cid)
    if not ins.get("running"):raise RuntimeError("Container must be running before opening a terminal")
    shell="/bin/sh"
    try:
        q=engine_cli(["exec",m["id"],"sh","-lc","command -v bash || command -v sh"],30).strip().splitlines();shell=q[-1].strip() if q else shell
    except Exception:pass
    p=_popen_engine(["exec","-i",m["id"],shell],True);token=secrets.token_urlsafe(24);s={"token":token,"containerId":m["id"],"containerName":m["name"],"shell":shell,"process":p,"chunks":[],"baseCursor":0,"created":time.time(),"lastAccess":time.time(),"closed":False,"exitCode":None}
    with _terminal_lock:_terminal_sessions[token]=s
    threading.Thread(target=_terminal_reader,args=(token,),daemon=True).start();return {"ok":True,"token":token,"container":m["name"],"shell":shell,"cursor":0}
def terminal_output(token,cursor):
    _cleanup_terminals()
    with _terminal_lock:
        s=_terminal_sessions.get(token)
        if not s:raise FileNotFoundError("terminal session")
        s["lastAccess"]=time.time();start=max(0,cursor-s["baseCursor"]);return {"output":"".join(s["chunks"][start:]),"cursor":s["baseCursor"]+len(s["chunks"]),"closed":s["closed"],"exitCode":s["exitCode"],"container":s["containerName"],"shell":s["shell"]}
def terminal_input(token,value):
    if not isinstance(value,str) or len(value.encode())>8192:raise ValueError("terminal input is too large")
    with _terminal_lock:
        s=_terminal_sessions.get(token)
        if not s:raise FileNotFoundError("terminal session")
        s["lastAccess"]=time.time();p=s["process"]
    if p.poll() is not None or not p.stdin:raise RuntimeError("terminal session is closed")
    p.stdin.write(value);p.stdin.flush();return {"ok":True}
def close_terminal(token):
    with _terminal_lock:s=_terminal_sessions.pop(token,None)
    if not s:return {"ok":True}
    p=s["process"]
    try:
        if p.stdin:p.stdin.close()
    except Exception:pass
    if p.poll() is None:
        try:p.terminate();p.wait(timeout=2)
        except Exception:
            try:p.kill()
            except Exception:pass
    return {"ok":True}
def stream_logs(h,cid):
    if not _log_stream_slots.acquire(blocking=False):
        h.send_json({"error":f"Live log stream limit reached ({MAX_LOG_STREAMS})"},429);return
    p=None
    try:
        p=_popen_engine(["logs","--follow","--tail",str(LOG_TAIL_DEFAULT),"--timestamps",_container_meta(cid)["id"]]);h.send_response(200);h.send_header("content-type","text/event-stream");h.send_header("cache-control","no-cache, no-store");h.send_header("connection","keep-alive");h.send_header("x-accel-buffering","no");h.send_security_headers();h.end_headers()
        h.wfile.write(b"retry: 3000\nevent: ready\ndata: {}\n\n");h.wfile.flush()
        for line in iter(p.stdout.readline,""):h.wfile.write(b"data: "+json.dumps({"line":line.rstrip("\n")}).encode()+b"\n\n");h.wfile.flush()
        h.wfile.write(b"event: ended\ndata: {}\n\n");h.wfile.flush()
    except (BrokenPipeError,ConnectionResetError):pass
    finally:
        if p and p.poll() is None:p.terminate()
        _log_stream_slots.release()

def _build_dashboard_snapshot():
    started=time.monotonic();errors={};inventory=[];registry={};stack_rows=[];container_rows=[]
    try:inventory=load_containers()
    except Exception as e:errors["inventory"]=str(e)
    try:registry=_build_registry()
    except Exception as e:errors["registry"]=str(e)
    try:stack_rows=discover_stacks()
    except Exception as e:errors["stacks"]=str(e)
    try:container_rows=containers(inventory=inventory,registry=registry) if inventory else []
    except Exception as e:errors["containers"]=str(e)
    data={"stacks":stack_rows,"containers":container_rows,"generatedAt":time.time(),"degraded":bool(errors),"errors":errors}
    record_timing("dashboardBuild",time.monotonic()-started)
    return data
def _dashboard_refresh_background():
    try:data=_build_dashboard_snapshot()
    except Exception:
        with _dashboard_lock:_dashboard_cache["refreshing"]=False;_dashboard_lock.notify_all()
        return
    with _dashboard_lock:
        _dashboard_cache.update(time=time.monotonic(),snapshot=data,refreshing=False);_dashboard_lock.notify_all()
def dashboard_snapshot(force=False):
    now=time.monotonic()
    with _dashboard_lock:
        snap=_dashboard_cache.get("snapshot");age=now-float(_dashboard_cache.get("time") or 0)
        if snap is not None and not force and age<DASHBOARD_CACHE_SECONDS:
            return {**snap,"cache":{"state":"fresh","ageMs":round(age*1000,1)}}
        if snap is not None and not force and age<DASHBOARD_STALE_SECONDS:
            if not _dashboard_cache["refreshing"]:
                _dashboard_cache["refreshing"]=True
                threading.Thread(target=_dashboard_refresh_background,daemon=True).start()
            return {**snap,"cache":{"state":"stale","ageMs":round(age*1000,1)}}
        if _dashboard_cache["refreshing"]:
            deadline=time.monotonic()+10
            while _dashboard_cache["refreshing"] and time.monotonic()<deadline:_dashboard_lock.wait(timeout=1)
            snap=_dashboard_cache.get("snapshot")
            if snap is not None and not force:
                age=time.monotonic()-float(_dashboard_cache.get("time") or 0)
                return {**snap,"cache":{"state":"coalesced","ageMs":round(age*1000,1)}}
        _dashboard_cache["refreshing"]=True
    try:data=_build_dashboard_snapshot()
    finally:
        if 'data' not in locals():
            with _dashboard_lock:_dashboard_cache["refreshing"]=False;_dashboard_lock.notify_all()
    with _dashboard_lock:
        _dashboard_cache.update(time=time.monotonic(),snapshot=data,refreshing=False);_dashboard_lock.notify_all()
    return {**data,"cache":{"state":"refreshed","ageMs":0.0}}
def _dashboard_warmer():
    # Refresh ahead of the stale window so a visitor never waits for a cold engine scan.
    while True:
        try:
            with _dashboard_lock:
                busy=_dashboard_cache["refreshing"]
                if not busy:_dashboard_cache["refreshing"]=True
            if not busy:_dashboard_refresh_background()
        except Exception as e:sys.stderr.write(f"dashboard warm-up failed: {e}\n")
        time.sleep(DASHBOARD_WARM_SECONDS)

def diagnostics():
    rt=runtime();age=max(0,time.monotonic()-float(_dashboard_cache.get("time") or 0));return {"timings":timing_snapshot(),"dashboardCache":{"ageMs":round(age*1000,1),"hasSnapshot":_dashboard_cache.get("snapshot") is not None,"refreshing":bool(_dashboard_cache.get("refreshing"))},"limits":{"engineDetailConcurrency":ENGINE_DETAIL_CONCURRENCY,"maxTerminals":MAX_TERMINAL_SESSIONS,"terminalIdleSeconds":TERMINAL_TTL,"terminalMaxLifetimeSeconds":TERMINAL_MAX_LIFETIME,"maxLogStreams":MAX_LOG_STREAMS,"logTail":LOG_TAIL_DEFAULT,"lifecycleVerifySeconds":LIFECYCLE_VERIFY_TIMEOUT,"lifecycleVerifyInterval":LIFECYCLE_VERIFY_INTERVAL,"lifecycleStableSamples":LIFECYCLE_STABLE_SAMPLES},"auth":auth_diagnostics(),"runtime":{"engine":rt["engine"],"socket":rt["socket"],"socketExists":Path(rt["socket"]).exists(),"context":rt.get("context")},"paths":{"mediaRoot":str(MEDIA_ROOT),"composeRoot":str(COMPOSE_ROOT),"envRoot":str(ENV_ROOT)},"stacks":{"path":str(COMPOSE_ROOT),"exists":COMPOSE_ROOT.is_dir(),"readable":os.access(COMPOSE_ROOT,os.R_OK),"selfStack":SELF_STACK},"discovery":discovery_diagnostics()}
# --- Built-in update checker --------------------------------------------------------------------
# Compares each container's image with its registry: a newer version tag for versioned images
# (1.2.3 -> 1.2.4) and a changed digest for moving tags (latest, testing). It only makes anonymous
# registry reads (manifest HEAD and tag list) and the local image inspect; nothing is pulled,
# recreated or changed. Results are cached and refreshed in the background, never per page view.
UPDATES_ENABLED=os.environ.get("ROGUEFORGE_UPDATES","true").strip().lower() not in ("0","false","no","off")
UPDATE_INTERVAL=max(0.0,min(168.0,float(os.environ.get("ROGUEFORGE_UPDATE_INTERVAL","6"))))*3600
UPDATE_TIMEOUT=max(3,min(60,int(os.environ.get("ROGUEFORGE_UPDATE_TIMEOUT","10"))))
UPDATE_CONCURRENCY=max(1,min(8,int(os.environ.get("ROGUEFORGE_UPDATE_CONCURRENCY","4"))))
UPDATE_MAX_TAG_PAGES=5
_updates={"data":None,"running":False,"error":None}; _updates_lock=threading.Lock(); _registry_tokens={}
_MANIFEST_ACCEPT=", ".join(("application/vnd.oci.image.index.v1+json","application/vnd.oci.image.manifest.v1+json","application/vnd.docker.distribution.manifest.list.v2+json","application/vnd.docker.distribution.manifest.v2+json"))
# prefix ("v" or ""), dotted numbers, optional variant suffix such as -alpine or -rc1.
_VERSION_TAG=re.compile(r"^(v?)(\d+(?:\.\d+){0,3})((?:[-_.][A-Za-z][A-Za-z0-9._-]*)?)$")
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**k):return None
def parse_image_ref(ref):
    """Return (registry, repository, tag), or None for images that cannot be checked."""
    ref=str(ref or "").strip()
    if not ref or ref.startswith("sha256:") or "@" in ref:return None
    first,_,rest=ref.partition("/")
    if rest and ("." in first or ":" in first or first=="localhost"):registry,path=first,rest
    else:registry,path="docker.io",ref
    if registry in ("index.docker.io","registry-1.docker.io"):registry="docker.io"
    if registry=="localhost" or registry.startswith("localhost:"):return None
    tag="latest"
    if ":" in path.rsplit("/",1)[-1]:path,tag=path.rsplit(":",1)
    if registry=="docker.io" and "/" not in path:path="library/"+path
    part=r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
    if not re.fullmatch(part+"(?:/"+part+")*",path) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}",tag):return None
    if not re.fullmatch(r"[A-Za-z0-9.-]+(?::\d+)?",registry):return None
    return registry,path,tag
def _parse_version_tag(tag):
    m=_VERSION_TAG.match(str(tag))
    return (m.group(1),tuple(int(x) for x in m.group(2).split(".")),m.group(3)) if m else None
def newest_version_tag(current,tags):
    """Newest tag with the same prefix, suffix and number of version parts as `current`.
    Returns (tag, "major"|"minor"|"patch") or ("", "")."""
    cur=_parse_version_tag(current)
    if not cur:return "",""
    best=None
    for t in tags:
        p=_parse_version_tag(t)
        if p and p[0]==cur[0] and p[2]==cur[2] and len(p[1])==len(cur[1]) and p[1]>cur[1] and (best is None or p[1]>best[1][1]):best=(t,p)
    if not best:return "",""
    idx=next(i for i,(x,y) in enumerate(zip(cur[1],best[1][1])) if x!=y)
    return best[0],("major" if idx==0 else "minor" if idx==1 else "patch")
def _registry_http(method,url,headers):
    # No redirects (a token must never follow one) and a bounded body.
    req=urllib.request.Request(url,method=method,headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req,timeout=UPDATE_TIMEOUT) as r:return r.status,r.headers,r.read(5_000_000)
    except urllib.error.HTTPError as e:
        try:body=e.read(1_000_000)
        except Exception:body=b""
        return e.code,e.headers,body
def _registry_token(challenge,repo):
    m=re.match(r"\s*Bearer\s+(.*)",challenge or "",re.I)
    if not m:return None
    p=dict(re.findall(r'(\w+)="([^"]*)"',m.group(1))); realm=p.get("realm","")
    if urlparse(realm).scheme!="https":return None
    q={"scope":p.get("scope") or f"repository:{repo}:pull"}
    if p.get("service"):q["service"]=p["service"]
    status,_,body=_registry_http("GET",realm+("&" if "?" in realm else "?")+urlencode(q),{"Accept":"application/json","User-Agent":"RogueForge/"+VERSION})
    if status!=200:return None
    d=json.loads(body or b"{}");return d.get("token") or d.get("access_token")
def _registry_get(registry,repo,method,path,accept="application/json"):
    base="https://registry-1.docker.io" if registry=="docker.io" else "https://"+registry
    key=(registry,repo);cached=_registry_tokens.get(key);token=cached[0] if cached and cached[1]>time.monotonic() else None
    for attempt in (0,1):
        headers={"Accept":accept,"User-Agent":"RogueForge/"+VERSION}
        if token:headers["Authorization"]="Bearer "+token
        status,rh,body=_registry_http(method,base+path,headers)
        if status!=401 or attempt:return status,rh,body
        token=_registry_token(rh.get("www-authenticate",""),repo)
        if not token:return status,rh,body
        _registry_tokens[key]=(token,time.monotonic()+240)
    return status,rh,body
def _registry_error(status):
    if status in (401,403):return "Registry requires authentication (private image); not checked"
    if status==404:return "Image or tag not found in the registry"
    if status==429:return "Registry rate limit reached; try again later"
    return f"Registry returned HTTP {status}"
def _remote_digest(registry,repo,tag):
    path=f"/v2/{repo}/manifests/{tag}"
    status,rh,_=_registry_get(registry,repo,"HEAD",path,_MANIFEST_ACCEPT);d=rh.get("docker-content-digest","") if status==200 else ""
    if d.startswith("sha256:"):return d
    status,rh,body=_registry_get(registry,repo,"GET",path,_MANIFEST_ACCEPT)
    if status!=200:raise RuntimeError(_registry_error(status))
    return rh.get("docker-content-digest") or "sha256:"+hashlib.sha256(body).hexdigest()
def _remote_tags(registry,repo):
    tags=[];path=f"/v2/{repo}/tags/list?n=1000"
    for _ in range(UPDATE_MAX_TAG_PAGES):
        status,rh,body=_registry_get(registry,repo,"GET",path)
        if status!=200:raise RuntimeError(_registry_error(status))
        tags+=[t for t in (json.loads(body or b"{}").get("tags") or []) if isinstance(t,str)]
        m=re.search(r'<([^>]+)>\s*;\s*rel="?next"?',rh.get("link","") or "")
        if not m or not m.group(1).startswith("/v2/"):break
        path=m.group(1)
    return tags
def _local_digests(ref):
    try:raw=json.loads(engine_cli(["image","inspect",ref],60) or "[]")
    except Exception:return set()
    x=raw[0] if isinstance(raw,list) and raw else raw
    if not isinstance(x,dict):return set()
    out={str(d).partition("@")[2] for d in (x.get("RepoDigests") or []) if "@" in str(d)}
    if str(x.get("Digest") or "").startswith("sha256:"):out.add(str(x["Digest"]))
    return out
def check_image(ref):
    r={"image":ref,"registry":"","repository":"","currentTag":"","latestTag":"","kind":"","semverDiff":"","updateAvailable":False,"error":"","note":""}
    parsed=parse_image_ref(ref)
    if not parsed:r["note"]="Local or digest-pinned image; not checked";return r
    registry,repo,tag=parsed;r.update(registry=registry,repository=repo,currentTag=tag)
    try:
        if _parse_version_tag(tag):
            latest,diff=newest_version_tag(tag,_remote_tags(registry,repo))
            if latest:r.update(updateAvailable=True,kind="tag",latestTag=latest,semverDiff=diff)
        else:
            local=_local_digests(ref);remote=_remote_digest(registry,repo,tag);r["latestTag"]=tag
            if not local:r["note"]="No registry digest recorded for this image; cannot compare"
            elif remote not in local:r.update(updateAvailable=True,kind="digest")
    except Exception as e:r["error"]=(str(e) or e.__class__.__name__)[:300]
    return r
def _updates_scan():
    rows=containers();refs=sorted({c["image"] for c in rows if c.get("image") and c["image"]!="unknown"})
    with ThreadPoolExecutor(max_workers=UPDATE_CONCURRENCY) as pool:results=dict(zip(refs,pool.map(check_image,refs)))
    items=[{**results[c["image"]],"name":c["name"],"stack":"" if c["project"]=="standalone" else c["project"],"service":c.get("service") or "","state":c["state"],"self":bool(c["selfProtected"])} for c in rows if c.get("image") in results]
    items.sort(key=lambda i:(not i["updateAvailable"],bool(i["error"]),i["stack"].lower(),i["name"].lower()))
    return {"checkedAt":int(time.time()),"total":len(items),"updates":sum(1 for i in items if i["updateAvailable"]),"items":items}
def _updates_worker():
    try:data=_updates_scan();err=None
    except Exception as e:data=None;err=(str(e) or e.__class__.__name__)[:300]
    with _updates_lock:
        if data is not None:_updates["data"]=data
        _updates["error"]=err;_updates["running"]=False
def updates_start():
    """Begin a background scan unless one is running. Returns True when a scan was started."""
    if not UPDATES_ENABLED or DEMO_MODE:return False
    with _updates_lock:
        if _updates["running"]:return False
        _updates["running"]=True
    threading.Thread(target=_updates_worker,name="update-check",daemon=True).start();return True
def updates_snapshot(start_if_empty=False):
    if start_if_empty and _updates["data"] is None:updates_start()
    with _updates_lock:
        d=dict(_updates["data"] or {"checkedAt":0,"total":0,"updates":0,"items":[]})
        d.update(enabled=UPDATES_ENABLED,checking=_updates["running"],error=_updates["error"] or "",intervalHours=UPDATE_INTERVAL/3600,nextCheckAt=_updates.get("next") or 0)
        if not UPDATES_ENABLED:d["message"]="Update checking is disabled (ROGUEFORGE_UPDATES=false)."
        return d
def _updates_scheduler():
    _updates["next"]=time.time()+45;time.sleep(45)
    while True:
        updates_start();wait=max(300.0,UPDATE_INTERVAL);_updates["next"]=time.time()+wait;time.sleep(wait)
def rogue_dashboard_status():
    # Read-only integration payload. Reuse RogueForge's existing cached dashboard
    # snapshot and in-memory operation history so RogueDashboard does not create a
    # second engine polling loop.
    snap=dashboard_snapshot(force=False);rt=runtime();stacks=list(snap.get("stacks") or []);items=list(snap.get("containers") or [])
    stack_states={"running":0,"partial":0,"stopped":0}
    for x in stacks:
        state=str(x.get("state") or "stopped");stack_states[state]=stack_states.get(state,0)+1
    with _operation_lock:
        ops=sorted(_operations.values(),key=lambda x:x.get("started",0),reverse=True)
        active=[x for x in ops if x.get("status")=="running"]
        failures=[x for x in ops if x.get("status") in ("failed","timed_out","cancelled")][:5]
    def compact_op(x):
        return {"id":x.get("id"),"target":x.get("target"),"action":x.get("action"),"status":x.get("status"),"started":x.get("started"),"ended":x.get("ended"),"failureReason":x.get("failureReason")}
    return {"ok":True,"service":"RogueForge","version":VERSION,"apiVersion":API_VERSION,"stateSchemaVersion":STATE_SCHEMA_VERSION,"engine":rt.get("engine"),"capabilities":{"lifecycle":True,"verifiedUpdates":True,"rollback":True,"liveLogs":True,"terminal":True},"stacks":{"total":len(stacks),**stack_states},"containers":{"total":len(items),"running":sum(1 for x in items if x.get("state")=="running")},"operations":{"active":len(active),"activeItems":[compact_op(x) for x in active[:5]],"recentFailures":[compact_op(x) for x in failures]},"degraded":bool(snap.get("degraded")),"errors":list((snap.get("errors") or {}).keys()),"cache":snap.get("cache") or {},"generatedAt":time.time()}

class Handler(BaseHTTPRequestHandler):
    server_version=f"RogueForge/{VERSION}"
    def log_message(self,fmt,*args):sys.stderr.write("%s - %s\n"%(self.log_date_time_string(),fmt%args))
    def send_security_headers(self):
        self.send_header("x-content-type-options","nosniff")
        self.send_header("x-frame-options","DENY")
        self.send_header("referrer-policy","no-referrer")
        self.send_header("permissions-policy","camera=(), microphone=(), geolocation=()")
        self.send_header("cross-origin-opener-policy","same-origin")
    def send_json(self,v,status=200,headers=None):
        raw=json.dumps(v,separators=(",",":")).encode()
        try:
            self.send_response(status);self.send_header("content-type","application/json");self.send_header("content-length",str(len(raw)));self.send_header("cache-control","no-store");self.send_security_headers()
            for n,c in (headers or {}).items():self.send_header(n,c)
            self.end_headers();self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError):return
    def session_payload(self):
        a=load_auth();token=cookie_value(self.headers.get("cookie",""),"rogueforge_session");return read_session(token,a) if a and token else None
    def require_auth(self,csrf=False):
        if not load_auth():self.send_json({"error":"administrator account is not configured","auth":auth_diagnostics()},503);return None
        s=self.session_payload()
        if not s:self.send_json({"error":"authentication required"},401);return None
        if csrf and not hmac.compare_digest(self.headers.get("x-csrf-token",""),s.get("csrf","")):self.send_json({"error":"invalid security token"},403);return None
        return s
    def session_cookie(self,token,clear=False,ttl=None):
        p=[f"rogueforge_session={token}","Path=/","HttpOnly","SameSite=Strict","Max-Age=0" if clear else f"Max-Age={ttl or SESSION_TTL}"]
        if self.headers.get("x-forwarded-proto","").split(",",1)[0].strip().lower()=="https":p.append("Secure")
        return "; ".join(p)
    def read_json(self):
        n=int(self.headers.get("content-length","0") or 0)
        if n>MAX_BODY:raise ValueError("request body too large")
        return json.loads(self.rfile.read(n) or b"{}")
    def send_static(self,rel):
        rel="index.html" if rel in ("","/") else rel.lstrip("/");p=(STATIC_DIR/rel).resolve()
        if STATIC_DIR not in p.parents and p!=STATIC_DIR:self.send_error(404);return
        if not p.is_file():p=STATIC_DIR/"index.html"
        d=p.read_bytes();self.send_response(200);self.send_header("content-type",mimetypes.guess_type(str(p))[0] or "application/octet-stream");self.send_header("content-length",str(len(d)));self.send_header("cache-control","no-store, max-age=0");self.send_header("pragma","no-cache");self.send_security_headers();self.end_headers();self.wfile.write(d)
    def do_HEAD(self):
        path=urlparse(self.path).path
        if path in ("/","/health") or path.startswith("/static/"):
            self.send_response(200);self.send_header("cache-control","no-store");self.send_security_headers();self.end_headers();return
        self.send_response(404);self.end_headers()
    def do_GET(self):
        try:
            u=urlparse(self.path);path=u.path
            if path=="/api/auth/session":a=load_auth();s=self.session_payload();self.send_json({"configured":bool(a),"authenticated":bool(s),"user":s.get("user") if s else None,"csrf":s.get("csrf") if s else None,"auth":auth_diagnostics()});return
            if path=="/api/status":rt=runtime();s=self.session_payload();self.send_json({"appVersion":VERSION,"engine":rt["engine"],"version":rt["version"],"apiVersion":rt["apiVersion"],"context":rt.get("context"),"demo":DEMO_MODE,"publicUrl":PUBLIC_URL,"authConfigured":bool(load_auth()),"socket":rt["socket"] if s else "Protected","stacksDir":str(COMPOSE_ROOT) if s else "Protected","composeRoot":str(COMPOSE_ROOT) if s else "Protected","envRoot":str(ENV_ROOT) if s else "Protected","mediaRoot":str(MEDIA_ROOT) if s else "Protected","iconsDir":str(ICONS_DIR) if s else "Protected"});return
            if path=="/api/dashboard":
                started=time.monotonic();session=self.session_payload();force=parse_qs(u.query).get("refresh")==["1"];snap=dashboard_snapshot(force=force);rt=runtime()
                status={"appVersion":VERSION,"engine":rt["engine"],"version":rt["version"],"apiVersion":rt["apiVersion"],"context":rt.get("context"),"demo":DEMO_MODE,"publicUrl":PUBLIC_URL,"authConfigured":bool(load_auth()),"socket":rt["socket"] if session else "Protected","stacksDir":str(STACKS_DIR) if session else "Protected","composeRoot":str(COMPOSE_ROOT) if session else "Protected","envRoot":str(ENV_ROOT) if session else "Protected","mediaRoot":str(MEDIA_ROOT) if session else "Protected","iconsDir":str(ICONS_DIR) if session else "Protected"}
                record_timing("dashboardRequest",time.monotonic()-started)
                self.send_json({"status":status,"stacks":snap["stacks"],"containers":snap["containers"],"cache":snap.get("cache"),"degraded":bool(snap.get("degraded")),"errors":snap.get("errors") or {},"auth":{"configured":bool(load_auth()),"authenticated":bool(session),"user":session.get("user") if session else None,"csrf":session.get("csrf") if session else None,"auth":auth_diagnostics()}});return
            if path=="/api/integrations/roguedashboard":self.send_json(rogue_dashboard_status());return
            if path=="/api/v2/status":self.send_json(rogue_dashboard_status());return
            if path=="/api/v2/contract":self.send_json(state_contract());return
            if path=="/api/stacks":self.send_json(discover_stacks());return
            if path=="/api/containers":self.send_json(containers());return
            if path=="/api/updates":
                if not self.require_auth():return
                self.send_json(updates_snapshot(start_if_empty=True));return
            if path=="/api/images":
                if not self.require_auth():return
                self.send_json(resource_images(force=parse_qs(u.query).get("refresh")==["1"]));return
            if path=="/api/volumes":
                if not self.require_auth():return
                self.send_json(resource_volumes(force=parse_qs(u.query).get("refresh")==["1"]));return
            if path=="/api/networks":
                if not self.require_auth():return
                self.send_json(resource_networks(force=parse_qs(u.query).get("refresh")==["1"]));return
            if path=="/api/operations":
                if not self.require_auth():return
                self.send_json(operation_list());return
            m=re.fullmatch(r"/api/operations/([A-Za-z0-9_-]+)",path)
            if m:
                if not self.require_auth():return
                self.send_json(operation_get(m.group(1)));return
            if path=="/health":runtime();self.send_json({"ok":True,"version":VERSION});return
            if path in ("/api/diagnostics","/api/discovery"):
                if not self.require_auth():return
                self.send_json(diagnostics() if path.endswith("diagnostics") else discovery_diagnostics());return
            m=re.fullmatch(r"/api/stacks/([^/]+)/update-preview",path)
            if m:
                if not self.require_auth():return
                self.send_json(stack_update_preview(m.group(1)));return
            m=re.fullmatch(r"/api/stacks/([^/]+)/(compose|env)",path)
            if m:
                if not self.require_auth():return
                name,kind=m.groups();p=compose_file(safe_stack(name)) if kind=="compose" else None;self.send_json({"name":p.name,"content":p.read_text(encoding="utf-8")} if p else stack_env(name));return
            m=re.fullmatch(r"/api/containers/([0-9a-fA-F]+)/(logs|inspect|image-status)",path)
            if m:
                if not self.require_auth():return
                cid,kind=m.groups();self.send_json({"logs":container_logs(cid)} if kind=="logs" else (inspect_container(cid) if kind=="inspect" else image_status(cid)));return
            if path=="/api/containers/stats":
                if not self.require_auth():return
                started=time.monotonic();data=container_stats();record_timing("containerStats",time.monotonic()-started);self.send_json(data);return
            m=re.fullmatch(r"/api/containers/([0-9a-fA-F]+)/logs/stream",path)
            if m:
                if not self.require_auth():return
                stream_logs(self,m.group(1));return
            m=re.fullmatch(r"/api/terminal/([A-Za-z0-9_-]+)",path)
            if m:
                if not self.require_auth():return
                try:cursor=max(0,int((parse_qs(u.query).get("cursor") or ["0"])[0]))
                except ValueError:cursor=0
                self.send_json(terminal_output(m.group(1),cursor));return
            self.send_static(path)
        except FileNotFoundError:self.send_json({"error":"not found"},404)
        except PermissionError as e:self.send_json({"error":str(e)},409)
        except (BrokenPipeError,ConnectionResetError):return
        except Exception as e:self.send_json({"error":str(e)},500)
    def do_POST(self):
        try:
            path=urlparse(self.path).path
            if path=="/api/auth/login":
                client=self.client_address[0]
                if not login_allowed(client):self.send_json({"error":"too many login attempts; try again later"},429);return
                a=load_auth();payload=self.read_json();valid=bool(a) and hmac.compare_digest(str(payload.get("username","")),a["username"]) and verify_password(payload.get("password",""),a)
                if not valid:login_allowed(client,False);time.sleep(.35);self.send_json({"error":"invalid username or password"},401);return
                login_allowed(client,True);token,s=make_session(a,bool(payload.get("remember")));self.send_json({"ok":True,"user":s["user"],"csrf":s["csrf"],"remember":s["ttl"]==REMEMBER_TTL},headers={"set-cookie":self.session_cookie(token,ttl=s["ttl"])});return
            if path=="/api/auth/logout":
                if not self.require_auth(csrf=True):return
                token=cookie_value(self.headers.get("cookie",""),"rogueforge_session")
                if token:end_session(token)
                self.send_json({"ok":True},headers={"set-cookie":self.session_cookie("",True)});return
            if path=="/api/operations":
                if not self.require_auth(csrf=True):return
                p=self.read_json();self.send_json(start_operation(str(p.get("scope") or ""),str(p.get("target") or ""),str(p.get("action") or "")),202);return
            m=re.fullmatch(r"/api/stacks/([^/]+)/(start|stop|restart|pull|recreate|update)",path)
            if m:
                if not self.require_auth(csrf=True):return
                n,a=m.groups();self.send_json(update_stack(n) if a=="update" else run_stack_action(n,a));return
            if path=="/api/images/remove":
                if not self.require_auth(csrf=True):return
                p=self.read_json();self.send_json(cleanup_images("one",p.get("id"),str(p.get("tag") or "")));return
            if path=="/api/images/prune":
                if not self.require_auth(csrf=True):return
                self.send_json(cleanup_images(str(self.read_json().get("mode") or "dangling")));return
            if path=="/api/volumes/remove":
                if not self.require_auth(csrf=True):return
                self.send_json(cleanup_volumes(self.read_json().get("names")));return
            if path=="/api/updates/check":
                if not self.require_auth(csrf=True):return
                updates_start();self.send_json(updates_snapshot());return
            if path=="/api/containers/update-all":
                if not self.require_auth(csrf=True):return
                ids=[x["id"] for x in containers() if not x.get("selfProtected")];self.send_json(bulk_container_action(ids,"update") if ids else {"ok":True,"action":"update","results":[]});return
            if path=="/api/containers/bulk":
                if not self.require_auth(csrf=True):return
                p=self.read_json();self.send_json(bulk_container_action(p.get("ids"),str(p.get("action") or "")));return
            m=re.fullmatch(r"/api/containers/([0-9a-fA-F]+)/(start|stop|restart|update|recreate|remove|check-update)",path)
            if m:
                if not self.require_auth(csrf=True):return
                self.send_json(container_action(*m.groups()));return
            m=re.fullmatch(r"/api/containers/([0-9a-fA-F]+)/terminal",path)
            if m:
                if not self.require_auth(csrf=True):return
                self.send_json(start_terminal(m.group(1)));return
            m=re.fullmatch(r"/api/terminal/([A-Za-z0-9_-]+)/input",path)
            if m:
                if not self.require_auth(csrf=True):return
                self.send_json(terminal_input(m.group(1),self.read_json().get("input","")));return
            self.send_json({"error":"not found"},404)
        except PermissionError as e:self.send_json({"error":str(e)},409)
        except ValueError as e:self.send_json({"error":str(e)},400)
        except (BrokenPipeError,ConnectionResetError):return
        except Exception as e:self.send_json({"error":str(e)},500)
    def do_PUT(self):
        try:
            if not self.require_auth(csrf=True):return
            path=urlparse(self.path).path;m=re.fullmatch(r"/api/stacks/([^/]+)/(compose|env)",path)
            if not m:self.send_json({"error":"not found"},404);return
            name,kind=m.groups();content=self.read_json().get("content")
            if kind=="env":self.send_json(save_stack_env(name,content));return
            self.send_json(save_stack_compose(name,content))
        except (BrokenPipeError,ConnectionResetError):return
        except Exception as e:self.send_json({"error":str(e)},500)
    def do_DELETE(self):
        try:
            parsed=urlparse(self.path);path=parsed.path
            if path=="/api/operations":
                if not self.require_auth(csrf=True):return
                raw=(parse_qs(parsed.query).get("keep") or ["0"])[0]
                if not raw.isdigit():self.send_json({"error":"keep must be a whole number"},400);return
                self.send_json(clear_operations(int(raw)));return
            m=re.fullmatch(r"/api/operations/([A-Za-z0-9_-]+)",path)
            if m:
                if not self.require_auth(csrf=True):return
                self.send_json(cancel_operation(m.group(1)));return
            m=re.fullmatch(r"/api/terminal/([A-Za-z0-9_-]+)",path)
            if not m:self.send_json({"error":"not found"},404);return
            if not self.require_auth(csrf=True):return
            self.send_json(close_terminal(m.group(1)))
        except (BrokenPipeError,ConnectionResetError):return
        except Exception as e:self.send_json({"error":str(e)},500)

def main():
    rt=runtime();a=auth_diagnostics()
    if not a["valid"]:sys.stderr.write(f"WARNING: authentication is not ready: {a}\n")
    srv=ThreadingHTTPServer((BIND,PORT),Handler)
    if UPDATES_ENABLED and UPDATE_INTERVAL and not DEMO_MODE:threading.Thread(target=_updates_scheduler,name="update-scheduler",daemon=True).start()
    if DASHBOARD_WARM_SECONDS and not DEMO_MODE:threading.Thread(target=_dashboard_warmer,name="dashboard-warmer",daemon=True).start()
    print(f"RogueForge {VERSION} listening on http://{BIND}:{PORT} ({rt['engine']}, {rt.get('context')})")
    try:srv.serve_forever()
    except KeyboardInterrupt:pass
    finally:srv.server_close()
if __name__=="__main__":main()
