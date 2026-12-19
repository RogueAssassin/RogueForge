import importlib.util, json, os, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; RELEASE=(ROOT/'VERSION').read_text().strip()
class RogueForgeTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.temp=tempfile.TemporaryDirectory();cls.root=Path(cls.temp.name);os.environ['ROGUEFORGE_DEMO']='true';os.environ['ROGUEFORGE_STACKS_DIR']=str(cls.root)
  spec=importlib.util.spec_from_file_location('rogueforge_test',ROOT/'rogueforge.py');cls.app=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.app)
 @classmethod
 def tearDownClass(cls):cls.temp.cleanup()
 def test_release_and_single_runtime(self):
  self.assertRegex(RELEASE,r'^\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?$')
  self.assertEqual(self.app.VERSION,RELEASE)
  self.assertFalse(any(ROOT.glob('rogueforge_v*.py')))
  for n in ('rogueforge_ext.py','rogueforge_live.py','rogueforge_discovery.py','upgrade.sh'):self.assertFalse((ROOT/n).exists())
 def test_configurable_roots(self):
  self.assertEqual(self.app.COMPOSE_ROOT,self.app.STACKS_DIR);self.assertEqual(self.app.ENV_ROOT,self.app.COMPOSE_ROOT)
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('ROGUEFORGE_MEDIA_ROOT',src);self.assertIn('ROGUEFORGE_COMPOSE_ROOT',src);self.assertIn('ROGUEFORGE_ENV_ROOT',src);self.assertIn('def stack_env_path',src)
 def test_external_backup_dirs(self):
  self.assertIn('update-backups',self.app.EXCLUDED_DIRS);self.assertIn('rogueforge-update-backups',self.app.EXCLUDED_DIRS)
  p=self.root/'x'/'compose.yaml';p.parent.mkdir();p.write_text('services: {}\n');b=self.app._backup_file(p,'compose-backups');self.assertFalse(str(b).startswith(str(self.root)));self.assertTrue(b.is_file())
 def test_podman_stats_array_and_name_alias(self):
  old=self.app.engine_cli;self.app.engine_cli=lambda *a,**k:json.dumps([{'ID':'a'*64,'Name':'dozzle','CPUPerc':'1.25%','MemUsage':'42MiB / 1GiB'}])
  try:d=self.app.container_stats();self.assertEqual(d['a'*12]['cpu'],'1.25%');self.assertEqual(d['dozzle']['memory'],'42MiB / 1GiB')
  finally:self.app.engine_cli=old
 def test_update_uses_verified_podman_replacement(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('pulled=engine_cli(["pull",m["image"]],900)',src);self.assertIn('engine_cli(["rename",m["id"],preserved],60)',src);self.assertIn('Update verification failed',src);self.assertIn('engine_cli(["rename",preserved,old_name],60)',src)
 def test_inventory_snapshot_performance(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('def containers(inventory=None,registry=None):',src);self.assertIn('N+1 remote Podman calls',src)
 def test_shared_inventory_cache(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('ROGUEFORGE_INVENTORY_CACHE',src);self.assertIn('def _load_containers_uncached():',src);self.assertIn('def load_containers(force=False):',src);self.assertIn('def invalidate_inventory():',src)
  self.assertNotIn('def discover_stacks():\n    reg=_build_registry(force=True)',src)
 def test_inventory_is_single_flight_and_api_first(self):
  calls=[];original=self.app._load_containers_uncached
  def slow():
   calls.append(1);import time;time.sleep(0.2);return [{"Id":"abc"}]
  self.app._load_containers_uncached=slow;self.app.invalidate_inventory()
  try:
   import threading;threads=[threading.Thread(target=self.app.load_containers) for _ in range(5)]
   [t.start() for t in threads];[t.join() for t in threads]
   self.assertEqual(len(calls),1);self.assertEqual(self.app.load_containers(),[{"Id":"abc"}]);self.assertEqual(len(calls),1)
  finally:self.app._load_containers_uncached=original;self.app.invalidate_inventory()
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('ROGUEFORGE_INVENTORY_SOURCE","api"',src);self.assertIn('def _dashboard_warmer():',src)
  self.assertIn('ROGUEFORGE_DASHBOARD_WARM',(ROOT/'compose.yaml').read_text());self.assertIn('ROGUEFORGE_INVENTORY_SOURCE',(ROOT/'.env.example').read_text())
 def test_media_server_stack_lifecycle(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('out=run_compose(stack,["stop"]);after=[];_verify_stack_stopped(stack)',src);self.assertIn('out=run_compose(stack,["restart"])',src);self.assertIn('Restart fallback after:',src)
  self.assertIn('out=run_compose(name,["pull"]);expected=_local_image_ids(before)',src);self.assertIn('run_compose(name,["up","-d","--force-recreate"])',src);self.assertNotIn('out+="\\n"+run_compose(name,["down"])',src)
 def test_http_disconnect_and_head_support(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('def do_HEAD(self):',src);self.assertIn('except (BrokenPipeError,ConnectionResetError)',src)
 def test_dashboard_snapshot_contract(self):
  backend=(ROOT/'rogueforge.py').read_text();frontend=(ROOT/'static/app.js').read_text()
  self.assertIn('/api/dashboard',backend);self.assertIn('function requestDashboard(force=false)',frontend);self.assertIn('const snapshot = await requestDashboard(force)',frontend)
  self.assertIn('DASHBOARD_CACHE_KEY',frontend);self.assertIn('hydrateDashboardSnapshot()',frontend);self.assertIn('sessionStorage.setItem',frontend)
  self.assertIn('if(!document.hidden) load({ quiet: true })',frontend);self.assertIn('visibilitychange',frontend)
  controls=(ROOT/'static/container-controls.js').read_text();self.assertIn('setTimeout(refreshContainerStats,1200)',controls);self.assertIn('setInterval(refreshContainerStats,15000)',controls)
 def test_media_server_compose_contract(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('PODMAN_COMPOSE_WARNING_LOGS',src);self.assertIn('stack_env_path(stack)',src)
  update=(ROOT/'update.sh').read_text();installer=(ROOT/'install.sh').read_text()
  self.assertIn('podman compose --env-file',update);self.assertNotIn('--pull never',update);self.assertNotIn('--pull never',installer)
 def test_active_project_discovery_precedence(self):
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('Active Compose labels are authoritative',src);self.assertIn('labelled_projects',src)
 def test_release_files(self):
  for f in ('compose.yaml','.env.example','README.md'):self.assertIn(RELEASE,(ROOT/f).read_text())
  wf=(ROOT/'.github/workflows/container.yml').read_text();self.assertIn('Validate release and frontend consistency',wf);self.assertNotIn('python3 tools/prepare_runtime.py',wf);self.assertNotIn('tools/apply_v0',wf);self.assertIn("branches: [main, testing, 'work/**']",wf);self.assertIn("if: github.ref_name == 'main' || github.ref_name == 'testing'",wf);self.assertNotIn('v0.8.7-testing',wf);self.assertIn('type=raw,value=testing',wf);self.assertNotIn('branch-${{ steps.version.outputs.safe_branch }}',wf)
  tools_py=list((ROOT/'tools').glob('*.py'));self.assertEqual(tools_py,[])
 def test_ui_quality(self):
  controls=(ROOT/'static/container-controls.js').read_text();css=(ROOT/'static/operations.css').read_text();operations=(ROOT/'static/operations.js').read_text();loader=(ROOT/'static/branding/branding-switch.js').read_text()
  self.assertIn('const iconKey=c.image||c.service||c.name',controls);self.assertIn('rf-action-primary',controls);self.assertIn('object-position:center',css);self.assertIn('function bestIdentity(key)',operations);self.assertNotIn('runtime-quality.js',loader);app=(ROOT/'static/app.js').read_text();self.assertIn('data-rf-config=',app);self.assertIn('data-rf-config-tab="compose"',app);self.assertIn('data-rf-config-tab="env"',app);self.assertNotIn('data-edit-stack="${attr(stack.name)}">Compose</button><button class="small-button" data-rf-env=',app)
 def test_static_assets_are_never_stale(self):
  src=(ROOT/'rogueforge.py').read_text();html=(ROOT/'static/index.html').read_text();css=(ROOT/'static/styles.css').read_text();app=(ROOT/'static/app.js').read_text()
  self.assertIn('cache-control","no-store, max-age=0"',src)
  self.assertNotIn('rf-app-footer',html);self.assertNotIn('rfFooterVersion',app)
  self.assertIn('Quick Actions final alignment fix',css)
  self.assertIn('display:grid!important',css);self.assertIn('text-align:center!important',css)
 def test_production_candidate_theme_preserves_branding(self):
  html=(ROOT/'static/index.html').read_text();app=(ROOT/'static/app.js').read_text();css=(ROOT/'static/styles.css').read_text()
  self.assertIn('/branding/rogueforge.svg',html);self.assertIn('rf-brand-crop',html);self.assertTrue((ROOT/'static/branding/rogueforge.svg').exists())
  self.assertIn('href="/theme.css"',html);self.assertLess(html.index('/branding/branding-switch.css'),html.index('/theme.css'))
  self.assertIn('prefers-color-scheme:light',css);self.assertNotIn('text-shadow:0',css)
  self.assertIn('<script src="/rogue-theme.js"></script>',html);self.assertIn('data-rogue-theme-menu',html);self.assertTrue((ROOT/'static/rogue-theme.js').exists())
  self.assertIn('rf-summary-icon',app);self.assertIn('rf-quick-icon',app);self.assertNotIn('rf-app-footer',html)
  self.assertIn('RogueForge 0.9 production-candidate visual system',css)
 def test_resource_relationships_and_cache(self):
  src=(ROOT/'rogueforge.py').read_text();app=(ROOT/'static/app.js').read_text();env=(ROOT/'.env.example').read_text()
  self.assertIn('ROGUEFORGE_RESOURCE_CACHE',src);self.assertIn('def _container_resource_snapshot()',src);self.assertIn('"containerCount"',src);self.assertIn('"containers":used',src)
  self.assertIn('?refresh=1',app);self.assertIn('resource-users',app);self.assertIn('invalidate_resource_cache()',src);self.assertIn('ROGUEFORGE_RESOURCE_CACHE=15',env)
 def test_read_only_runtime_resource_inventory(self):
  src=(ROOT/'rogueforge.py').read_text();html=(ROOT/'static/index.html').read_text();app=(ROOT/'static/app.js').read_text()
  for route in ('/api/images','/api/volumes','/api/networks'):self.assertIn(route,src)
  for view in ('images','volumes','networks'):self.assertIn(f'id="view-{view}"',html);self.assertIn(f'data-view="{view}"',html)
  self.assertIn('async function loadResource(kind',app);self.assertIn('function renderImages()',app);self.assertIn('function renderVolumes()',app);self.assertIn('function renderNetworks()',app)
  self.assertNotIn('/api/volumes/prune',src);self.assertNotIn('/api/networks/prune',src)
 def test_frontend_optional_dom_nodes_are_safe(self):
  app=(ROOT/'static/app.js').read_text()
  self.assertIn('const setText =',app);self.assertIn('const setHtml =',app)
  for selector in ('#stackCount','#containerCount','#engineRuntime','#engineInitial','#engineVersion','#apiVersion'):
   self.assertNotIn(f'$("'+selector+'").textContent',app)
  self.assertIn('setText("#engineName", "Connection error")',app)
 def test_no_version_named_frontend_assets(self):
  names=[p.name for p in (ROOT/'static').iterdir() if p.is_file()]
  self.assertFalse(any(n.startswith('v0') for n in names))
  html=(ROOT/'static/index.html').read_text();self.assertNotIn('/v080',html)
 def test_detailed_env_reference_and_canonical_layout(self):
  env=(ROOT/'.env.example').read_text();compose=(ROOT/'compose.yaml').read_text();installer=(ROOT/'install.sh').read_text();update=(ROOT/'update.sh').read_text();docs=(ROOT/'docs/CONTAINER_DEPLOYMENT.md').read_text()
  self.assertIn('RogueForge Default Environment Configuration',env)
  self.assertIn('ROGUEFORGE_INSTALL_DIR=/opt/media-server/rogueforge',env);self.assertIn('ROGUEFORGE_DATA_DIR=/opt/media-server/rogueforge/data',env)
  self.assertIn('ROGUEFORGE_COMPOSE_ROOT=/opt/media-server',env);self.assertIn('ROGUEFORGE_ENV_ROOT=/opt/media-server',env);self.assertIn('ROGUEFORGE_STACKS_DIR=/opt/media-server',env)
  self.assertIn('${ROGUEFORGE_DATA_DIR:-/opt/media-server/rogueforge/data}:/opt/rogueforge/data',compose)
  self.assertIn('cp .env.example .env',installer);self.assertIn('Existing .env files are never replaced',installer);self.assertIn('SOURCE_REF=${ROGUEFORGE_SOURCE_REF:-$DEFAULT_SOURCE_REF}',installer)
  self.assertIn('X.Y.Z-rcN',update);self.assertNotIn('COMPOSE_ROOT=/opt/media-server/compose',update)
  self.assertIn('Stop      -> stop, then verify stopped state',docs);self.assertIn('Update    -> pull, verify target image IDs',docs)
 def test_testing_updater_and_roots(self):
  u=(ROOT/'update.sh').read_text();compose=(ROOT/'compose.yaml').read_text();env=(ROOT/'.env.example').read_text();installer=(ROOT/'install.sh').read_text()
  self.assertIn('DEFAULT_TEST_BRANCH="testing"',u);self.assertIn('IMAGE_TAG=testing',u);self.assertIn('REF="$BRANCH"; CHANNEL=testing',u);self.assertIn('/tmp}/rogueforge/update-backups',u)
  for key in ('ROGUEFORGE_MEDIA_ROOT','ROGUEFORGE_COMPOSE_ROOT','ROGUEFORGE_ENV_ROOT'):
   self.assertIn(key,compose);self.assertIn(key,env);self.assertIn(key,u);self.assertIn(key,installer)
  self.assertIn('ROGUEFORGE_INVENTORY_CACHE=2',env);self.assertIn(f'VERSION={RELEASE}',installer)
 def test_updater_does_not_self_overwrite_mid_run(self):
  u=(ROOT/'update.sh').read_text()
  first=u.index('install -m 0644 "$BACKUP/compose.download"')
  health=u.index('RogueForge $CHANNEL update complete.')
  refresh=u.index('install -m 0755 "$BACKUP/update.download" "$INSTALL_DIR/update.sh"')
  self.assertGreater(refresh,health);self.assertGreater(refresh,first)
  self.assertIn('bash -n update.sh',(ROOT/'.github/workflows/container.yml').read_text())
 def test_stack_lifecycle_uses_internal_serialization_and_recovery(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('_stack_mutation_lock',src);self.assertIn('already has a lifecycle operation in progress',src)
  self.assertIn('def _verify_stack_started(',src);self.assertIn('def _verify_stack_stopped(',src)
  self.assertIn('Recovery: restoring stack after',src);self.assertIn('Recovery: restoring previous image references and stack state',src)
  self.assertIn('if action=="update":\n            if not before:raise RuntimeError("Update safety check failed',src)
  self.assertIn('finally:lock.release()',src)
  self.assertIn('does not depend on,',src);self.assertIn('external media-server lock files',src)
 def test_lightweight_lifecycle_and_logging_hardening(self):
  src=(ROOT/'rogueforge.py').read_text();live=(ROOT/'static/live-ops.js').read_text();env=(ROOT/'.env.example').read_text();compose=(ROOT/'compose.yaml').read_text()
  self.assertIn('LIFECYCLE_VERIFY_INTERVAL',src);self.assertIn('LIFECYCLE_STABLE_SAMPLES',src);self.assertIn('def _stack_snapshot_ready(',src)
  self.assertIn('def _verify_updated_images(',src);self.assertIn('Update image verification failed',src);self.assertIn('expected_images=_local_image_ids(before)',src)
  self.assertIn('["stop"]',src);self.assertIn('["restart"]',src);self.assertIn('["up","-d","--force-recreate"]',src)
  self.assertIn('LOG_TAIL_DEFAULT',src);self.assertIn('event: ended',src);self.assertIn('RF_LOG_MAX_LINES = 3000',live);self.assertIn('requestAnimationFrame(flushLiveLines)',live);self.assertIn("addEventListener('ended'",live);self.assertIn('Paused · buffering',live);self.assertIn('setTimeout(renderLiveLines,120)',live)
  self.assertIn('ROGUEFORGE_LIFECYCLE_VERIFY_INTERVAL=0.5',env);self.assertIn('ROGUEFORGE_LOG_TAIL=200',env);self.assertIn('ROGUEFORGE_LOG_TAIL:',compose)
 def test_container_actions_share_lifecycle_lock_and_verify(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('def _container_action_unlocked(',src);self.assertIn('def _verify_container_state(',src)
  self.assertIn('lock_key=m["project"] if m.get("composeManaged") else f"container:{m[\'id\']}"',src)
  self.assertIn('state=_verify_container_state(m["name"],action!="stop")',src)
  self.assertIn('already has a lifecycle operation in progress',src)
  self.assertIn('engine_cli(["inspect",str(identifier)],30)',src)
 def test_operation_history_persistence_is_bounded_and_serializable(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('OPERATION_PERSIST_INTERVAL=1.0',src);self.assertIn('OPERATION_PERSIST_OUTPUT=32000',src)
  self.assertIn('if not force and now-_operation_last_persist<OPERATION_PERSIST_INTERVAL:return',src)
  self.assertIn('row={k:v for k,v in item.items() if k!="process"}',src)
  self.assertIn('row["output"]=row["output"][-OPERATION_PERSIST_OUTPUT:]',src)
  self.assertIn('_save_operations(force=True)',src)
 def test_prerelease_version_stamping_is_safe(self):
  wf=(ROOT/'.github/workflows/container.yml').read_text()
  self.assertIn('([-.][A-Za-z0-9.]+)*',wf);self.assertIn('grep -q "VERSION=\\"${VERSION}\\"" rogueforge.py',wf)
 def test_operation_timeout_and_progress_metadata(self):
  src=(ROOT/'rogueforge.py').read_text();ops=(ROOT/'static/operations.js').read_text();env=(ROOT/'.env.example').read_text();compose=(ROOT/'compose.yaml').read_text()
  self.assertIn('ROGUEFORGE_OPERATION_TIMEOUT',src);self.assertIn('threading.Timer(timeout,expire)',src);self.assertIn('status="timed_out"',src);self.assertIn('"stepCount"',src);self.assertIn('"currentStep"',src);self.assertIn('"failureReason"',src)
  self.assertIn('option value="timed_out"',ops);self.assertIn('Step ${Number(o.stepIndex||0)}/${Number(o.stepCount)}',ops)
  self.assertIn('ROGUEFORGE_OPERATION_TIMEOUT=900',env);self.assertIn('ROGUEFORGE_OPERATION_TIMEOUT:',compose)
 def test_server_backed_operations_closeout(self):
  src=(ROOT/'rogueforge.py').read_text();ops=(ROOT/'static/operations.js').read_text();app=(ROOT/'static/app.js').read_text()
  self.assertIn('ROGUEFORGE_OPERATIONS_FILE',src);self.assertIn('def start_operation(',src);self.assertIn('def cancel_operation(',src);self.assertIn('def _op_compose(',src);self.assertIn('subprocess.Popen(cmd',src);self.assertIn('/api/operations',src)
  self.assertIn("nativeFetch('/api/operations'",ops);self.assertIn('waitOperation',ops);self.assertIn('data-rf-cancel-op',ops);self.assertNotIn('localStorage.getItem(HISTORY_KEY)',ops)
  self.assertIn('async function refreshRuntimeInventory()',app);self.assertIn('await refreshRuntimeInventory()',app)
  self.assertIn('composePath',src);self.assertIn('directory',src);self.assertIn('Pin operations to the exact Compose path',src)
 def test_v140_logging_operations_and_github_alignment(self):
  live=(ROOT/'static/live-ops.js').read_text();html=(ROOT/'static/index.html').read_text();ops=(ROOT/'static/operations.js').read_text();readme=(ROOT/'README.md').read_text();road=(ROOT/'MILESTONES.md').read_text();change=(ROOT/'CHANGELOG.md').read_text()
  self.assertIn('id="liveLogLevel"',html);self.assertIn('option value="error"',html);self.assertIn('option value="warn"',html)
  self.assertIn("const level=$('#liveLogLevel')?.value||'all'",live);self.assertIn('rfLive.reconnects++',live);self.assertIn('reconnect',live)
  self.assertIn('stepElapsed=',ops);self.assertIn('current step',ops)
  self.assertRegex(readme,r'RELEASE-2.8.1%20(?:TESTING|STABLE)');self.assertIn('## Rogue ecosystem',readme)
  self.assertIn('## 2.0.0 — Stable operations platform',road);self.assertIn('## 2.0.0 (testing)',change)
 def test_v150_update_preview_and_env_revision_policy(self):
  src=(ROOT/'rogueforge.py').read_text();app=(ROOT/'static/app.js').read_text();env=(ROOT/'.env.example').read_text();update=(ROOT/'update.sh').read_text();road=(ROOT/'MILESTONES.md').read_text()
  self.assertIn('def stack_update_preview(name):',src);self.assertIn('/update-preview',src)
  self.assertIn('localUpdatePending',src);self.assertIn('remoteChecked',src)
  self.assertIn('/update-preview',app);self.assertIn('Affected services:',app);self.assertIn('immutable image IDs',app)
  self.assertNotIn('Rev 150 update',env);self.assertNotIn('ROGUEFORGE_ENV_REV=150',env)
  self.assertNotIn('append_env_revision 150',update);self.assertIn('Existing installs keep their current',road)
  self.assertNotIn('cp .env.example .env\nfi\nset_env',update)
 def test_pre20_rogue_dashboard_integration(self):
  src=(ROOT/'rogueforge.py').read_text();env=(ROOT/'.env.example').read_text();update=(ROOT/'update.sh').read_text();road=(ROOT/'MILESTONES.md').read_text();readme=(ROOT/'README.md').read_text()
  self.assertIn('def rogue_dashboard_status():',src);self.assertIn('/api/integrations/roguedashboard',src)
  block=src[src.index('def rogue_dashboard_status():'):src.index('class Handler')]
  self.assertIn('"capabilities"',block);self.assertIn('"recentFailures"',block);self.assertIn('dashboard_snapshot(force=False)',block)
  self.assertNotIn('"socket"',block);self.assertNotIn('"composeRoot"',block);self.assertNotIn('"output"',block)
  self.assertIn('RogueForge Default Environment Configuration',env)
  self.assertNotIn('Rev 150 update',env);self.assertNotIn('Rev 160 update',env);self.assertNotIn('ROGUEFORGE_ENV_REV=',env)
  self.assertNotIn('append_env_revision 160',update);self.assertIn('stable operations platform',readme);self.assertIn('## 2.0.0 — Stable operations platform',road)
 def test_v200_contract_baseline(self):
  env=(ROOT/'.env.example').read_text();update=(ROOT/'update.sh').read_text();road=(ROOT/'MILESTONES.md').read_text();change=(ROOT/'CHANGELOG.md').read_text();readme=(ROOT/'README.md').read_text()
  self.assertIn('Environment Revision Policy',env)
  self.assertNotIn('Rev 150 update',env);self.assertNotIn('Rev 160 update',env);self.assertNotIn('ROGUEFORGE_ENV_REV=',env)
  self.assertNotIn('append_env_revision',update)
  self.assertIn('## 2.0.0 — Stable operations platform',road);self.assertIn('## 2.1.0 — Post-2.0 development',road)
  self.assertIn('## 2.0.0 (testing)',change);self.assertIn('final 1.x cleanup baseline',change)
  self.assertRegex(readme,r'RELEASE-2.8.1%20(?:TESTING|STABLE)');self.assertIn('stable operations platform',readme)
 def test_v200_api_and_state_contract(self):
  src=(ROOT/'rogueforge.py').read_text();road=(ROOT/'MILESTONES.md').read_text();env=(ROOT/'.env.example').read_text();readme=(ROOT/'README.md').read_text()
  self.assertIn('API_VERSION="2"; STATE_SCHEMA_VERSION=1',src)
  self.assertIn('def state_contract():',src);self.assertIn('/api/v2/status',src);self.assertIn('/api/v2/contract',src)
  self.assertIn('"apiVersion":API_VERSION',src);self.assertIn('"stateSchemaVersion":STATE_SCHEMA_VERSION',src)
  self.assertIn('"backwardCompatibleFrom":"1.9.0"',src)
  self.assertIn('## 2.0.0 — Stable operations platform',road);self.assertIn('## 2.1.0 — Post-2.0 development',road)
  self.assertNotIn('ROGUEFORGE_ENV_REV=',env);self.assertIn('stable operations platform',readme)
 def test_current_release_baseline(self):
  self.assertEqual((ROOT/'VERSION').read_text().strip(),'2.8.1')
  src=(ROOT/'rogueforge.py').read_text();road=(ROOT/'MILESTONES.md').read_text()
  self.assertIn('ROGUEFORGE_OPERATIONS_FILE',src);self.assertIn('def _load_containers_uncached()',src);self.assertIn('/api/dashboard',src)
  self.assertIn('## 2.0.0 — Stable operations platform',road)
 def test_transactional_stack_editor_writes(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('def _atomic_write(path,content):',src);self.assertIn('os.fsync(f.fileno())',src);self.assertIn('os.replace(tmp,path)',src)
  self.assertIn('def _transactional_stack_save(name,kind,content):',src);self.assertIn('validate_stack(name)',src);self.assertIn('rogueforge-restore-',src)
  self.assertIn('def save_stack_compose(name,content):return _transactional_stack_save(name,"compose",content)',src)
  self.assertIn('def save_stack_env(name,content):return _transactional_stack_save(name,"env",content)',src)
  self.assertNotIn('backup=_backup_file(p,"compose-backups");p.write_text(content,encoding="utf-8")',src)
 def test_stack_update_verification_and_rollback_foundation(self):
  src=(ROOT/'rogueforge.py').read_text()
  self.assertIn('def _stack_running_snapshot(name):',src);self.assertIn('def _verify_stack_running(name,before,timeout=None):',src)
  self.assertIn('Update safety check failed: stack has no running containers to preserve',src)
  self.assertIn('rollbackAttempted',src);self.assertIn('def _restore_stack_images(before):',src);self.assertIn('engine_cli(["tag",image_id,image_ref],60)',src)
  self.assertIn('str(c.get("state","")).lower()!="running"',src);self.assertNotIn('["config","--format","json"]',src)
  self.assertIn("Rollback {'succeeded' if rollback_ok else 'failed'}",src)
 def test_v092_dashboard_coalescing_and_swr(self):
  src=(ROOT/'rogueforge.py').read_text();app=(ROOT/'static/app.js').read_text();env=(ROOT/'.env.example').read_text();compose=(ROOT/'compose.yaml').read_text()
  self.assertIn('DASHBOARD_CACHE_SECONDS',src);self.assertIn('DASHBOARD_STALE_SECONDS',src);self.assertIn('def dashboard_snapshot(force=False):',src)
  self.assertIn('threading.Thread(target=_dashboard_refresh_background,daemon=True).start()',src);self.assertIn('invalidate_dashboard_cache()',src)
  self.assertIn('record_timing("dashboardBuild"',src);self.assertIn('record_timing("containerInventory"',src);self.assertIn('record_timing("containerStats"',src)
  self.assertIn('let dashboardRequest=null;',app);self.assertIn('function requestDashboard(force=false)',app);self.assertIn('?refresh=1',app);self.assertIn('await load({quiet:true,force:true})',app)
  self.assertIn('ROGUEFORGE_DASHBOARD_CACHE=3',env);self.assertIn('ROGUEFORGE_DASHBOARD_STALE=30',env);self.assertIn('ROGUEFORGE_DASHBOARD_CACHE:',compose)
 def test_v093_asset_graph_security_and_release_hygiene(self):
  root=(ROOT/'static/index.html').read_text();app=(ROOT/'static/app.js').read_text();brand=(ROOT/'static/branding/branding-switch.js').read_text();ops=(ROOT/'static/operations.js').read_text();src=(ROOT/'rogueforge.py').read_text()
  self.assertFalse((ROOT/'static/runtime-quality.js').exists())
  self.assertEqual(root.count('src="/operations.js"'),1);self.assertEqual(root.count('href="/operations.css"'),1)
  self.assertNotIn("script.src='/operations.js'",app);self.assertNotIn('/operations.js',brand);self.assertIn('function bestIdentity(key)',ops);self.assertIn("row.querySelector('.rf-action-secondary')",(ROOT/'static/live-ops.js').read_text())
  for header in ('x-frame-options','referrer-policy','permissions-policy','cross-origin-opener-policy'):self.assertIn(header,src)
  self.assertIn('h.send_security_headers();h.end_headers()',src)
  for path in ('static/app.js','static/container-controls.js','static/operations.js','static/live-ops.js','static/branding/branding-switch.js'):
   self.assertNotRegex((ROOT/path).read_text(),r'v0\.[0-9]')
  self.assertNotIn('container-row-v0',(ROOT/'static/container-controls.js').read_text());self.assertNotIn('container-head-v0',(ROOT/'static/container-controls.css').read_text());self.assertNotIn('container-actions-v0',(ROOT/'static/live-ops.js').read_text())

 def test_v094_runtime_limits_and_partial_dashboard(self):
  src=(ROOT/'rogueforge.py').read_text();env=(ROOT/'.env.example').read_text();compose=(ROOT/'compose.yaml').read_text()
  for key in ('ROGUEFORGE_ENGINE_DETAIL_CONCURRENCY','ROGUEFORGE_MAX_TERMINALS','ROGUEFORGE_TERMINAL_TTL','ROGUEFORGE_TERMINAL_MAX_LIFETIME','ROGUEFORGE_MAX_LOG_STREAMS'):
   self.assertIn(key,src);self.assertIn(key,env);self.assertIn(key,compose)
  self.assertIn('with _engine_detail_slots:',src);self.assertIn('Terminal session limit reached',src);self.assertIn('_log_stream_slots.acquire(blocking=False)',src)
  self.assertIn('"degraded":bool(errors)',src);self.assertIn('"errors":errors',src);self.assertIn('errors["inventory"]',src);self.assertIn('errors["stacks"]',src)
 def test_activity_clear_and_trim_keep_running(self):
  app=self.app;saved_file,saved_ops=app.OPERATIONS_FILE,dict(app._operations)
  try:
   app.OPERATIONS_FILE=self.root/'operations-test.json'
   app._operations.clear()
   for i in range(8):app._operations[f'done{i}']={'id':f'done{i}','status':'success','started':100+i,'output':'x'}
   app._operations['live']={'id':'live','status':'running','started':50,'output':''}
   result=app.clear_operations(3)
   self.assertEqual(result['removed'],5);self.assertEqual(result['kept'],3)
   ids={o['id'] for o in result['operations']}
   self.assertEqual(ids,{'live','done7','done6','done5'})
   result=app.clear_operations(0)
   self.assertEqual([o['id'] for o in result['operations']],['live'])
   self.assertEqual(json.loads(app.OPERATIONS_FILE.read_text())[0]['id'],'live')
  finally:
   app.OPERATIONS_FILE=saved_file;app._operations.clear();app._operations.update(saved_ops)
  src=(ROOT/'rogueforge.py').read_text();ops=(ROOT/'static/operations.js').read_text()
  self.assertIn('ROGUEFORGE_OPERATIONS_KEEP',src);self.assertIn('if path=="/api/operations":',src)
  self.assertIn('/api/operations?keep=',ops);self.assertIn('id="rfOperationsClear"',ops);self.assertNotIn('<details open="${',ops)
 def test_image_ref_parsing(self):
  p=self.app.parse_image_ref
  self.assertEqual(p("nginx:1.27"),("docker.io","library/nginx","1.27"));self.assertEqual(p("nginx"),("docker.io","library/nginx","latest"))
  self.assertEqual(p("linuxserver/radarr:latest"),("docker.io","linuxserver/radarr","latest"));self.assertEqual(p("docker.io/library/redis:7"),("docker.io","library/redis","7"))
  self.assertEqual(p("ghcr.io/rogueassassin/rogueforge:2.4.1"),("ghcr.io","rogueassassin/rogueforge","2.4.1"));self.assertEqual(p("reg.local:5000/a/b:1"),("reg.local:5000","a/b","1"))
  for bad in ("","localhost/app:1","nginx@sha256:"+"a"*64,"sha256:"+"a"*64,"UPPER/Case:1","ghcr.io/x/y:bad tag"):self.assertIsNone(p(bad),bad)
 def test_newest_version_tag(self):
  n=self.app.newest_version_tag
  self.assertEqual(n("2.4.1",["2.4.1","2.4.2","2.5.0","3.0.0","latest","2.4.3-rc1","2.4"]),("3.0.0","major"))
  self.assertEqual(n("2.4.1",["2.4.2","2.4.10","2.4.9"]),("2.4.10","patch"));self.assertEqual(n("2.4.1",["2.5.0","2.4.1"]),("2.5.0","minor"))
  self.assertEqual(n("1.27-alpine",["1.27","1.28","1.28-alpine","1.29-perl"]),("1.28-alpine","minor"));self.assertEqual(n("v1.2.0",["1.3.0","v1.2.1"]),("v1.2.1","patch"))
  self.assertEqual(n("2.4.1",["2.4.1","2.4.0"]),("",""));self.assertEqual(n("latest",["2.0"]),("",""))
 def test_check_image_tag_digest_and_errors(self):
  a=self.app;saved=(a._remote_tags,a._remote_digest,a._local_digests)
  try:
   a._remote_tags=lambda reg,repo:["2.4.1","2.4.2"];r=a.check_image("ghcr.io/x/y:2.4.1");self.assertTrue(r["updateAvailable"]);self.assertEqual((r["kind"],r["latestTag"],r["semverDiff"]),("tag","2.4.2","patch"))
   a._remote_digest=lambda *x:"sha256:new";a._local_digests=lambda ref:{"sha256:old"};r=a.check_image("ghcr.io/x/y:latest");self.assertEqual((r["updateAvailable"],r["kind"]),(True,"digest"))
   a._local_digests=lambda ref:{"sha256:new"};self.assertFalse(a.check_image("ghcr.io/x/y:latest")["updateAvailable"])
   a._local_digests=lambda ref:set();r=a.check_image("ghcr.io/x/y:latest");self.assertFalse(r["updateAvailable"]);self.assertTrue(r["note"])
   def boom(*x):raise RuntimeError("Registry returned HTTP 500")
   a._remote_digest=boom;self.assertIn("500",a.check_image("ghcr.io/x/y:latest")["error"]);self.assertTrue(a.check_image("localhost/app:1")["note"])
  finally:a._remote_tags,a._remote_digest,a._local_digests=saved
 def test_updates_scan_and_snapshot(self):
  a=self.app;saved=(a.containers,a.check_image)
  try:
   a.containers=lambda:[{"name":"db","image":"postgres:16","project":"standalone","service":None,"state":"running","selfProtected":False},{"name":"app","image":"ghcr.io/x/y:1.0.0","project":"media","service":"app","state":"running","selfProtected":False}]
   a.check_image=lambda ref:{"image":ref,"updateAvailable":ref.startswith("ghcr"),"error":"","note":""}
   d=a._updates_scan();self.assertEqual((d["total"],d["updates"],d["items"][0]["name"],d["items"][1]["stack"]),(2,1,"app",""))
   a._updates["data"]=d;s=a.updates_snapshot();self.assertEqual(s["updates"],1);self.assertFalse(s["checking"])
  finally:a.containers,a.check_image=saved;a._updates["data"]=None
 def test_update_checker_is_builtin_not_a_sidecar(self):
  c=(ROOT/'compose.yaml').read_text();self.assertNotIn('wud',c.lower());self.assertIn('ROGUEFORGE_UPDATES',c)
  src=(ROOT/'rogueforge.py').read_text();self.assertIn('if path=="/api/updates":',src);self.assertIn('if path=="/api/updates/check":',src)

 def test_image_cleanup_only_removes_unused(self):
  a=self.app;saved=(a.resource_images,a.engine_cli,a.invalidate_inventory);calls=[]
  rows=[{"id":"sha256:"+"1"*64,"repository":"ghcr.io/x/app","tag":"1.0","inUse":True,"size":10},{"id":"sha256:"+"2"*64,"repository":"ghcr.io/x/app","tag":"0.9","inUse":False,"size":5},{"id":"sha256:"+"3"*64,"repository":"<none>","tag":"<none>","inUse":False,"size":7}]
  def cli(args,timeout=0):
   calls.append(args)
   if args[1].startswith("bad"):raise RuntimeError("image is in use")
   return ""
  try:
   a.resource_images=lambda force=False:[dict(r) for r in rows];a.engine_cli=cli;a.invalidate_inventory=lambda:None
   r=a.cleanup_images("unused");self.assertEqual(r["removed"],["ghcr.io/x/app:0.9","3"*64]);self.assertEqual(calls,[["rmi","ghcr.io/x/app:0.9"],["rmi","3"*64]])
   self.assertEqual(r["reclaimedBytes"],12);self.assertTrue(r["ok"])
   calls.clear();r=a.cleanup_images("dangling");self.assertEqual(len(r["removed"]),1);self.assertEqual(calls,[["rmi","3"*64]])
   calls.clear();r=a.cleanup_images("one","1"*12);self.assertEqual((r["removed"],calls),([],[]));self.assertEqual(r["skipped"][0]["reason"],"in use by a container")
   calls.clear();r=a.cleanup_images("one","2"*12,"0.9");self.assertEqual(calls,[["rmi","ghcr.io/x/app:0.9"]])
   with self.assertRaises(ValueError):a.cleanup_images("everything")
   with self.assertRaises(ValueError):a.cleanup_images("one","not-an-id")
   with self.assertRaises(ValueError):a.cleanup_images("one","f"*12)
   rows.append({"id":"sha256:"+"4"*64,"repository":"bad","tag":"1","inUse":False});calls.clear()
   r=a.cleanup_images("one","4"*12);self.assertFalse(r["ok"]);self.assertIn("in use",r["failed"][0]["error"])
  finally:a.resource_images,a.engine_cli,a.invalidate_inventory=saved
 def test_volume_cleanup_never_touches_mounted_or_invalid_names(self):
  a=self.app;saved=(a.resource_volumes,a.engine_cli,a.invalidate_inventory);calls=[]
  try:
   a.resource_volumes=lambda force=False:[{"name":"data","inUse":True},{"name":"scratch","inUse":False}];a.engine_cli=lambda args,timeout=0:calls.append(args) or "";a.invalidate_inventory=lambda:None
   r=a.cleanup_volumes(["data","scratch","../etc","missing"]);self.assertEqual(r["removed"],["scratch"]);self.assertEqual(calls,[["volume","rm","scratch"]])
   self.assertEqual([s["reason"] for s in r["skipped"]],["mounted by a container","invalid volume name","volume not found"])
   with self.assertRaises(ValueError):a.cleanup_volumes([])
   with self.assertRaises(ValueError):a.cleanup_volumes("scratch")
  finally:a.resource_volumes,a.engine_cli,a.invalidate_inventory=saved
 def test_cleanup_routes_require_csrf_and_ui_is_wired(self):
  src=(ROOT/'rogueforge.py').read_text()
  for route in ('/api/images/remove','/api/images/prune','/api/volumes/remove'):
   i=src.index(f'if path=="{route}":');self.assertIn('require_auth(csrf=True)',src[i:i+120])
  html=(ROOT/'static/index.html').read_text();self.assertIn('/cleanup.js',html);self.assertIn('imagesPruneUnused',html);self.assertIn('volumesPruneUnused',html)

 def test_sessions_survive_restart_and_remember_me(self):
  a=self.app;saved=(a.SESSIONS_FILE,dict(a._sessions))
  try:
   a.SESSIONS_FILE=self.root/'sessions.json';a._sessions.clear();auth={"username":"administrator","salt":"s","passwordHash":"h"}
   token,s=a.make_session(auth,True);self.assertEqual(s["ttl"],a.REMEMBER_TTL)
   short,s2=a.make_session(auth);self.assertEqual(s2["ttl"],a.SESSION_TTL)
   raw=a.SESSIONS_FILE.read_text();self.assertNotIn(token,raw);self.assertNotIn(short,raw)
   a._sessions.clear();a._load_sessions()
   self.assertEqual(a.read_session(token,auth)["user"],"administrator")
   a.end_session(token);a._sessions.clear();a._load_sessions()
   self.assertIsNone(a.read_session(token,auth));self.assertIsNotNone(a.read_session(short,auth))
   a._sessions[a._session_key(short)]["expires"]=1;a._save_sessions();a._sessions.clear();a._load_sessions()
   self.assertIsNone(a.read_session(short,auth))
   fresh,_=a.make_session(auth);self.assertIsNone(a.read_session(fresh,dict(auth,passwordHash="changed")))
  finally:a.SESSIONS_FILE=saved[0];a._sessions.clear();a._sessions.update(saved[1])
 def test_session_cookie_survives_unreadable_neighbours(self):
  read=self.app.cookie_value
  for header in ('rogueforge_session=abc','consent={"a":1, "b":2}; rogueforge_session=abc','my cookie=x y; rogueforge_session=abc','flag; wp[0]=1; rogueforge_session=abc','rogueforge_session=abc; x=["a"]'):
   self.assertEqual(read(header,'rogueforge_session'),'abc',header)
  self.assertEqual(read('other_rogueforge_session=no','rogueforge_session'),'');self.assertEqual(read('','rogueforge_session'),'')
 def test_responsive_shell_and_sign_in_form(self):
  html=(ROOT/'static/index.html').read_text();css=(ROOT/'static/ui.css').read_text();js=(ROOT/'static/layout.js').read_text();app=(ROOT/'static/app.js').read_text()
  self.assertIn('viewport-fit=cover',html);self.assertIn('id="tabbar"',html);self.assertIn('/layout.js',html);self.assertIn('tabbarMore',js)
  for token in ('max-width:720px','min-width:721px','pointer:coarse','env(safe-area-inset-bottom)'):self.assertIn(token,css)
  self.assertNotIn('linear-gradient',css);self.assertNotIn('backdrop-filter:blur',css)
  for token in ('autocomplete="username"','autocomplete="current-password"','id="loginRemember"'):self.assertIn(token,html)
  self.assertIn('remember: $("#loginRemember").checked',app)

if __name__=='__main__':unittest.main()
