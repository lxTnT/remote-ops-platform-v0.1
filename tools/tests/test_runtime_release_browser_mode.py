"""The bounded same-material browser mode transition and its real consumers."""

from __future__ import annotations

import hashlib
import ast
import importlib.util
import io
import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from runtime_release.config import (
    APP_DATABASE_CLIENTS, APP_DATABASE_INIT_CLIENTS, CONTROLLED_CAPABILITY_KEY,
    GATEWAY_DATABASE_CLIENTS, GATEWAY_DATABASE_INIT_CLIENTS, SECRET_BINDINGS,
    ConfigPlan, ConfigRevision, SourceIdentity, create_plan, render_role_expectations,
    browser_mode_template_transition, validate_browser_target,
    render_env, parse_env, reconcile_config, project_generated_material_role_expectations,
)
from runtime_release.core import canonical_bytes, ReleaseError
from test_runtime_release_config import actual_draft, Resolver

HTTP_TEMPLATE = "remote-ops-p2-003-http.conf.template"
HTTPS_TEMPLATE = "remote-ops-p2-003.conf.template"
FIELDS = (
    "BROWSER_TRANSPORT_MODE", "BROWSER_NGINX_TEMPLATE", "APP_CORS_ORIGINS",
    "GATEWAY_BROWSER_ALLOWED_ORIGINS", "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
)


def seal_browser_material(root: Path) -> SourceIdentity:
    root.mkdir(exist_ok=True)
    root.chmod(0o700)
    (root / "nginx").mkdir(exist_ok=True)
    version = {"schema_version": 2, "layout": "flat-v2", "source_commit": "a" * 40,
               "product_version": "v2"}
    files = {
        "VERSION.json": canonical_bytes(version),
        "SOURCE-COMMIT.txt": b"a" * 40 + b"\n",
        "nginx/" + HTTP_TEMPLATE: b"# sealed synthetic HTTP template\n",
        "nginx/" + HTTPS_TEMPLATE: b"# sealed synthetic HTTPS template\n",
    }
    for name, raw in files.items():
        (root / name).write_bytes(raw)
    entries = {}
    if (root / "MANIFEST-SHA256.txt").exists():
        entries = dict(line.split("  ", 1)[::-1] for line in
                       (root / "MANIFEST-SHA256.txt").read_text().splitlines())
    entries.update({name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()})
    manifest = "".join(digest + "  " + name + "\n" for name, digest in entries.items())
    (root / "MANIFEST-SHA256.txt").write_bytes(manifest.encode())
    return SourceIdentity(str(root), "a" * 40, hashlib.sha256(canonical_bytes(version)).hexdigest())


def browser_revision(source: SourceIdentity, name: str, mode: str,
                     *, template: str | None = None, roles=None) -> ConfigRevision:
    draft = actual_draft()
    values = dict(draft.values)
    origin = mode + "://portal.example.invalid"
    values.update({"BROWSER_TRANSPORT_MODE": mode,
                   "BROWSER_NGINX_TEMPLATE": template or (HTTP_TEMPLATE if mode == "http" else HTTPS_TEMPLATE),
                   "APP_CORS_ORIGINS": json.dumps([origin]),
                   "GATEWAY_BROWSER_ALLOWED_ORIGINS": json.dumps([origin]),
                   "GATEWAY_GUACAMOLE_BROWSER_ORIGIN": origin})
    if roles is None:
        roles = dict(draft.role_values)
        for role in ("api", "sync-worker", "revoke-worker"):
            roles[role] = replace(roles[role], environment={**roles[role].environment,
                "APP_BROWSER_TRANSPORT_MODE": "http", "APP_CORS_ORIGINS": '["http://portal.example.invalid"]'})
        roles["api"] = replace(roles["api"], environment={**roles["api"].environment, "APP_LOG_LEVEL": "INFO"})
        for role in ("gateway", "gateway-worker"):
            roles[role] = replace(roles[role], environment={**roles[role].environment,
                "GATEWAY_BROWSER_TRANSPORT_MODE": "http",
                "GATEWAY_BROWSER_ALLOWED_ORIGINS": '["http://portal.example.invalid"]',
                "GATEWAY_GUACAMOLE_BROWSER_ORIGIN": "http://portal.example.invalid"})
    return ConfigRevision.from_values(name, "synthetic", source, values,
        role_values=roles, capability_rules=draft.capability_rules)


class BrowserModeTests(unittest.TestCase):
    def test_frozen_revision_and_nonmode_plan_digests_remain_identical(self):
        # Captured from the authorized 64ed87b config module, with the same
        # deterministic fixture; these hashes cover all serialized fields.
        source = SourceIdentity('/opt/remote-ops/versions/synthetic', 'a'*40, 'b'*64)
        base = browser_revision(source, 'base', 'http')
        target = ConfigRevision.from_values('ordinary', 'synthetic', source,
            {**base.values, 'APP_LOG_LEVEL': 'DEBUG'}, role_values=base.role_values,
            capability_rules=base.capability_rules)
        plan = create_plan(base, target, allowed_fields=('APP_LOG_LEVEL',),
                           plan_id='frozen-ordinary-plan')
        expected = (
            '7d5031647a7fcf881d1c47025c5864a0b4bcda5074b735f0a61f8c24307b7a7a',
            '17da0536b6b4b0945aa4af381f8580286bfabbb7127ada18720d99a28f638707',
            '06f7e834f6fa85681de01b6ba63ee4163c6511e4d55bde5188413fe96beaea83',
        )
        self.assertEqual(tuple(hashlib.sha256(canonical_bytes(item.to_mapping())).hexdigest()
                               for item in (base, target, plan)), expected)
        self.assertEqual(ConfigRevision.from_mapping(base.to_mapping()), base)

    def test_same_source_sealed_mode_plan(self):
        with TemporaryDirectory() as directory:
            source = seal_browser_material(Path(directory))
            base = browser_revision(source, "http", "http")
            target = browser_revision(source, "https", "https", roles=base.role_values)
            plan = create_plan(base, target, allowed_fields=FIELDS, plan_id="mode-switch")
            self.assertEqual(plan.source, source)
            self.assertEqual(ConfigRevision.from_mapping(target.to_mapping()), target)

    def test_retained_absolute_target_and_http_origins_cannot_execute(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = seal_browser_material(root)
            base = browser_revision(source, "base", "http")
            absolute = browser_revision(source, "retained", "https", roles=base.role_values,
                template=str(root / "nginx" / HTTPS_TEMPLATE))
            retained = ConfigRevision.from_mapping(absolute.to_mapping())
            self.assertEqual(retained.to_mapping(), absolute.to_mapping())
            mismatched = ConfigRevision.from_values("origins-http", "synthetic", source,
                {**base.values, "BROWSER_TRANSPORT_MODE": "https", "BROWSER_NGINX_TEMPLATE": HTTPS_TEMPLATE},
                role_values=base.role_values, capability_rules=base.capability_rules)
            for target, fields in ((retained, FIELDS), (mismatched, FIELDS[:2])):
                with self.subTest(target=target.revision):
                    self.assertEqual(browser_mode_template_transition(base.values,target.values,
                        source=source,approved_fields=fields),HTTPS_TEMPLATE)
                    with self.assertRaisesRegex(ReleaseError, "CONFIG_BROWSER_TARGET_INVALID"):
                        create_plan(base, target, allowed_fields=fields)
                    with self.assertRaisesRegex(ReleaseError, "CONFIG_BROWSER_TARGET_INVALID"):
                        render_role_expectations(base.role_values, base_values=base.values,
                            target_values=target.values, approved_fields=fields, source=source)

    def test_target_pure_rules_match_unchanged_native_validator(self):
        from urllib.parse import urlsplit
        path = Path(__file__).parents[2]/'deploy/p2-003/scripts/validate-browser-origin.py'
        parsed = ast.parse(path.read_bytes())
        functions = {'validate_transport_mode','validate_nginx_template','validate_origin','validate'}
        constants = {'ORIGIN_KEYS','TRANSPORT_MODE_KEY','TRANSPORT_MODES','NGINX_TEMPLATE_KEY',
                     'NGINX_CONFIG_KEY','NGINX_TEMPLATES','PLACEHOLDER_MARKERS'}
        nodes = [node for node in parsed.body if
                 isinstance(node, ast.FunctionDef) and node.name in functions or
                 isinstance(node, ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants
                                                       for t in node.targets)]
        native = {'json':json,'urlsplit':urlsplit,'Path':Path}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),native)
        base = browser_revision(SourceIdentity('/synthetic','a'*40),'base','https').values
        cases = [('valid-https',dict(base))]
        def with_origin(origin):
            return {**base,'APP_CORS_ORIGINS':json.dumps([origin]),
                    'GATEWAY_BROWSER_ALLOWED_ORIGINS':json.dumps([origin]),
                    'GATEWAY_GUACAMOLE_BROWSER_ORIGIN':origin}
        cases.append(('valid-ipv6-port',with_origin('https://[2001:db8::1]:8443')))
        http = browser_revision(SourceIdentity('/synthetic','a'*40),'http','http').values
        cases.append(('valid-http',dict(http)))
        for label,origin in (
            ('scheme','http://portal.example.invalid'),('path','https://portal.example.invalid/'),
            ('credentials','https://user:pass@portal.example.invalid'),
            ('query','https://portal.example.invalid?a=1'),('fragment','https://portal.example.invalid#x'),
            ('whitespace',' https://portal.example.invalid'),('placeholder','https://<approved-browser-origin>'),
            ('port-zero','https://portal.example.invalid:0'),('port-large','https://portal.example.invalid:65536'),
            ('port-text','https://portal.example.invalid:no'),('ipv6','https://[invalid]')):
            cases.append((label,with_origin(origin)))
        for label,patch_values in (
            ('absolute-template',{'BROWSER_NGINX_TEMPLATE':'/synthetic/nginx/'+HTTPS_TEMPLATE}),
            ('wrong-template',{'BROWSER_NGINX_TEMPLATE':HTTP_TEMPLATE}),
            ('mode',{'BROWSER_TRANSPORT_MODE':'HTTP'}),('config-path',{'BROWSER_NGINX_CONFIG_FILE':''}),
            ('json',{'APP_CORS_ORIGINS':'['}),('json-scalar',{'APP_CORS_ORIGINS':'"https://portal.example.invalid"'}),
            ('array-empty',{'GATEWAY_BROWSER_ALLOWED_ORIGINS':'[]'}),
            ('array-many',{'APP_CORS_ORIGINS':'["https://portal.example.invalid","https://other.example.invalid"]'}),
            ('array-type',{'APP_CORS_ORIGINS':'[1]'}),
            ('different-origin',{'GATEWAY_GUACAMOLE_BROWSER_ORIGIN':'https://other.example.invalid'}),
            ('different-spelling',{'GATEWAY_GUACAMOLE_BROWSER_ORIGIN':'https://portal.example.invalid:443'})):
            cases.append((label,{**base,**patch_values}))
        missing = dict(base);missing.pop('GATEWAY_GUACAMOLE_BROWSER_ORIGIN')
        cases.append(('missing',missing))
        for label,values in cases:
            with self.subTest(case=label):
                native['load_env'] = lambda _path:values
                try: native['validate'](Path('/unused')); expected = True
                except (KeyError,TypeError,ValueError): expected = False
                try: validate_browser_target(values); actual = True
                except ReleaseError: actual = False
                self.assertEqual(actual,expected)
                self.assertEqual(actual,label.startswith('valid-'))

    def test_real_mode_consumers_and_https_followup(self):
        with TemporaryDirectory() as directory:
            source = seal_browser_material(Path(directory))
            base = browser_revision(source, "http", "http")
            target = browser_revision(source, "https", "https", roles=base.role_values)
            actual = render_role_expectations(base.role_values, base_values=base.values,
                target_values=target.values, approved_fields=FIELDS, source=source)
            for role in ("api", "sync-worker", "revoke-worker"):
                self.assertEqual(actual[role].environment["APP_BROWSER_TRANSPORT_MODE"], "https")
            for role in ("gateway", "gateway-worker"):
                self.assertEqual(actual[role].environment["GATEWAY_BROWSER_TRANSPORT_MODE"], "https")
            self.assertEqual(actual["app-mysql"], base.role_values["app-mysql"])
            # Ordinary followups consume the completed role projection and
            # retain the current HTTPS mode and all three Origin values.
            followup = render_role_expectations(actual, base_values=target.values,
                target_values={**target.values, "APP_LOG_LEVEL": "DEBUG"},
                approved_fields=("APP_LOG_LEVEL",), source=source)
            self.assertEqual(followup["api"].environment["APP_BROWSER_TRANSPORT_MODE"], "https")
            self.assertEqual(followup['api'].environment['APP_CORS_ORIGINS'],target.values['APP_CORS_ORIGINS'])
            self.assertEqual(followup['gateway'].environment['GATEWAY_BROWSER_ALLOWED_ORIGINS'],
                             target.values['GATEWAY_BROWSER_ALLOWED_ORIGINS'])
            self.assertEqual(followup['gateway'].environment['GATEWAY_GUACAMOLE_BROWSER_ORIGIN'],
                             target.values['GATEWAY_GUACAMOLE_BROWSER_ORIGIN'])

    def test_reverse_and_canonical_paths_are_bounded(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = seal_browser_material(root)
            http = browser_revision(source, "http", "http",
                template=str(root / "nginx" / HTTP_TEMPLATE))
            https = browser_revision(source, "https", "https", roles=http.role_values)
            create_plan(http, https, allowed_fields=FIELDS)
            self.assertEqual(ConfigRevision.from_mapping(https.to_mapping()).to_mapping(), https.to_mapping())
            # A canonical historical base can prove candidate provenance;
            # execution always requires the native logical target selector.
            http_target = browser_revision(source, "http-target", "http", roles=https.role_values)
            create_plan(https, http_target, allowed_fields=FIELDS)
            projected = render_role_expectations(https.role_values, base_values=https.values,
                target_values=http_target.values, approved_fields=FIELDS, source=source)
            self.assertEqual(projected['gateway'].environment['GATEWAY_BROWSER_TRANSPORT_MODE'], 'http')

    def test_invalid_mode_template_authorization_and_source_cases(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = seal_browser_material(root)
            base = browser_revision(source, "base", "http")
            bad = ["other.conf.template", str(root.parent / HTTPS_TEMPLATE),
                   "nginx/../nginx/" + HTTPS_TEMPLATE, "./nginx/" + HTTPS_TEMPLATE,
                   str(root / 'nginx' / '..' / 'nginx' / HTTPS_TEMPLATE), HTTP_TEMPLATE]
            for value in bad:
                with self.subTest(value=value), self.assertRaises(ReleaseError):
                    target = browser_revision(source, "bad", "https", template=value, roles=base.role_values)
                    create_plan(base, target, allowed_fields=FIELDS)
            target = browser_revision(source, 'target', 'https', roles=base.role_values)
            for missing in FIELDS:
                with self.subTest(missing=missing), self.assertRaises(ReleaseError):
                    create_plan(base, target, allowed_fields=tuple(k for k in FIELDS if k != missing))
            unchanged_mode = browser_revision(source, 'template-only', 'http',
                template=HTTPS_TEMPLATE, roles=base.role_values)
            with self.assertRaises(ReleaseError):
                create_plan(base, unchanged_mode, allowed_fields=FIELDS)
            with self.assertRaises(ReleaseError):
                render_role_expectations(base.role_values, base_values=base.values,
                    target_values=target.values, approved_fields=FIELDS)
            with self.assertRaises(ReleaseError):
                create_plan(base, target, allowed_fields=FIELDS,
                    current_values={**target.values, 'BROWSER_NGINX_TEMPLATE': '/external/'+HTTPS_TEMPLATE})
            for field in ('API_IMAGE', 'BROWSER_NGINX_CONFIG_FILE', CONTROLLED_CAPABILITY_KEY):
                with self.subTest(generated=field), self.assertRaises(ReleaseError):
                    values = {**target.values, field: 'changed'}
                    other = ConfigRevision.from_values('other', 'synthetic', source, values,
                        role_values=base.role_values, capability_rules=base.capability_rules)
                    create_plan(base, other, allowed_fields=(*FIELDS, field))

    def test_seal_and_immutable_source_drift_denied_in_both_consumers(self):
        for mutation in ('template', 'manifest', 'version', 'source', 'digest',
                         'symlink', 'writable-manifest', 'writable-template', 'foreign-owner'):
            with self.subTest(mutation=mutation), TemporaryDirectory() as directory:
                root = Path(directory)
                source = seal_browser_material(root)
                base = browser_revision(source, 'base', 'http')
                target = browser_revision(source, 'target', 'https', roles=base.role_values)
                if mutation == 'template':
                    (root/'nginx'/HTTPS_TEMPLATE).write_bytes(b'drift')
                elif mutation == 'manifest':
                    (root/'MANIFEST-SHA256.txt').write_text('0'*64+'  nginx/'+HTTPS_TEMPLATE+'\n')
                elif mutation == 'version':
                    (root/'VERSION.json').write_bytes(b'[]')
                elif mutation == 'source':
                    (root/'SOURCE-COMMIT.txt').write_text('b'*40+'\n')
                elif mutation == 'digest':
                    source = replace(source, material_digest='f'*64)
                    base = replace(base, source=source)
                    target = replace(target, source=source)
                elif mutation.startswith('writable-'):
                    if os.name != 'posix': continue
                    path = root/'MANIFEST-SHA256.txt' if mutation == 'writable-manifest' else root/'nginx'/HTTPS_TEMPLATE
                    path.chmod(0o666)
                elif mutation == 'foreign-owner':
                    if os.name != 'posix': continue
                    os.chown(root/'nginx'/HTTPS_TEMPLATE, 65534, -1)
                else:
                    path=root/'nginx'/HTTPS_TEMPLATE;path.unlink()
                    try: path.symlink_to(root/'nginx'/HTTP_TEMPLATE)
                    except OSError: continue  # Covered with real POSIX ownership in Linux gate.
                with self.assertRaises(ReleaseError):
                    create_plan(base, target, allowed_fields=FIELDS)
                with self.assertRaises(ReleaseError):
                    render_role_expectations(base.role_values, base_values=base.values,
                        target_values=target.values, approved_fields=FIELDS, source=source)

    def test_reconcile_and_material_projection_do_not_gain_generated_permission(self):
        with TemporaryDirectory() as directory:
            source=seal_browser_material(Path(directory))
            base=browser_revision(source,'base','http')
            target=browser_revision(source,'target','https',roles=base.role_values)
            with self.assertRaises(ReleaseError):
                project_generated_material_role_expectations(base.role_values,
                    base_values=base.values,target_values=target.values,
                    base_source=source,target_source=source)
            with self.assertRaises(ReleaseError):
                reconcile_config(base.values,target.values,target.values,action='adopt',fields=FIELDS)

    @unittest.skipUnless(importlib.util.find_spec('pydantic') and importlib.util.find_spec('pydantic_settings'),
                         'Cookie Settings checked with the existing local dependency runtime')
    def test_mode_projection_drives_existing_cookie_settings_without_override(self):
        repository=Path(__file__).parents[2]
        modules=[]
        for label,path in [('backend',repository/'backend/app/core/config.py'),
                           ('gateway',repository/'gateway/app/config.py')]:
            spec=importlib.util.spec_from_file_location('browser_mode_'+label,path)
            module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module
            spec.loader.exec_module(module);modules.append(module)
        for mode in ('http','https'):
            origin=mode+'://portal.example.invalid'
            backend=modules[0].Settings(_env_file=None,environment='controlled-test',
                database_url='sqlite://',browser_transport_mode=mode,cors_origins=[origin])
            gateway=modules[1].Settings(_env_file=None,environment='controlled-test',
                database_url='sqlite://',api_base_url='https://api.example.invalid',
                gateway_key='synthetic-key-123456789',control_key='synthetic-control-123456789',
                event_key='synthetic-event-123456789',browser_transport_mode=mode,
                browser_allowed_origins=[origin],guacamole_browser_origin=origin)
            self.assertEqual(backend.auth_cookie_secure,mode=='https')
            self.assertEqual(gateway.browser_cookie_secure,mode=='https')


class ModeComposeRenderer:
    """Real render validation, isolated Compose IO with fixed role semantics."""
    def __init__(self, roles):
        self.roles=roles

    def render_json(self, _template, values, *, project_directory=None):
        services={}
        for role,snapshot in self.roles.items():
            value=snapshot.to_mapping();environment=dict(snapshot.environment)
            for key in environment:
                if key in values:environment[key]=values[key]
            if role in (*APP_DATABASE_CLIENTS,*APP_DATABASE_INIT_CLIENTS):
                if 'APP_BROWSER_TRANSPORT_MODE' in environment:
                    environment['APP_BROWSER_TRANSPORT_MODE']=values['BROWSER_TRANSPORT_MODE']
            if role in (*GATEWAY_DATABASE_CLIENTS,*GATEWAY_DATABASE_INIT_CLIENTS):
                if 'GATEWAY_BROWSER_TRANSPORT_MODE' in environment:
                    environment['GATEWAY_BROWSER_TRANSPORT_MODE']=values['BROWSER_TRANSPORT_MODE']
            services[role]={'image':snapshot.image or 'synthetic/image:fixed',
                'environment':environment,'command':list(snapshot.command),
                'ports':value['ports'],'networks':{x['name']:{k:v for k,v in x.items() if k!='name'} for x in value['networks']},
                'volumes':value['volumes'],'secrets':[
                    {'source':x.compose_name,'target':x.target} if x.target else x.compose_name
                    for x in snapshot.secret_refs],
                'restart':'unless-stopped'}
            if snapshot.user is not None:services[role]['user']=snapshot.user
        secrets={binding.compose_name:{'file':
                    values[binding.source_key] if not project_directory or os.path.isabs(values[binding.source_key])
                    else os.path.join(project_directory,values[binding.source_key])}
                 for binding in SECRET_BINDINGS if values.get(binding.source_key)}
        return {'services':services,'secrets':secrets}


@unittest.skipUnless(os.name=='posix', 'Root-owned normal CLI publication uses POSIX filesystem')
class BrowserModeCliTests(unittest.TestCase):
    def test_public_import_plan_apply_preparation_stage_and_new_facade_instance_publish(self):
        from runtime_release.application import RuntimeApplication
        from runtime_release.cli import main
        from runtime_release.operations import FakeActionAdapter
        from test_runtime_release_application import RuntimeApplicationTests,_layout_result
        with TemporaryDirectory() as directory:
            top=Path(directory);registry,version=RuntimeApplicationTests()._fixture(top)
            source=seal_browser_material(version)
            base=browser_revision(source,'http','http')
            renderer=ModeComposeRenderer(base.role_values)
            def factory(**kwargs):
                app=RuntimeApplication(**kwargs,adapter=FakeActionAdapter(),renderer=renderer,
                                       material_verifier=_layout_result)
                app.resolver=Resolver(False)
                return app
            app=factory(registry_root=registry,environment='synthetic',version_root=version)
            app.store.bootstrap(base)
            (version/'.env').write_bytes(render_env(base,capability_resolver=Resolver(False)).encode())
            common=['--registry-root',str(registry),'--environment','synthetic','--version-directory',str(version)]
            desired=browser_revision(source,'https','https',roles=base.role_values,
                template=str(version/'nginx'/HTTPS_TEMPLATE))
            # Retained pre-fix revisions/plans remain readable, but the normal
            # publisher rejects their target before renderer/live/stage IO.
            invalid_targets = [replace(desired,revision='retained-absolute'), ConfigRevision.from_values('origins-http','synthetic',source,
                {**base.values,'BROWSER_TRANSPORT_MODE':'https','BROWSER_NGINX_TEMPLATE':HTTPS_TEMPLATE},
                role_values=base.role_values,capability_rules=base.capability_rules)]
            for invalid in invalid_targets:
                fields = FIELDS if invalid.revision == 'retained-absolute' else FIELDS[:2]
                app.store._write_immutable_revision(invalid)
                retained = ConfigPlan('retained-pre-fix','synthetic',base.revision,invalid.revision,
                    source,tuple(sorted(fields)),base.content_fingerprint,invalid.content_fingerprint,'0'*64)
                body = retained.to_mapping()
                body.pop('plan_id');body.pop('plan_fingerprint')
                retained = replace(retained,plan_fingerprint=hashlib.sha256(canonical_bytes(body)).hexdigest())
                operation = app.engine.plan_config(config_plan=retained,project='synthetic',
                    metadata={'config_plan':retained.to_mapping(),'requires_file_publish':True})
                before = (version/'.env').read_bytes()
                with patch.object(app,'_ensure_renderer',side_effect=AssertionError('target must reject before IO')):
                    with self.assertRaisesRegex(ReleaseError,'CONFIG_BROWSER_TARGET_INVALID'):
                        app._publish_config_files(operation,'stage')
                self.assertEqual((version/'.env').read_bytes(),before)
                self.assertEqual(app.store.read_revision(invalid.revision).to_mapping(),invalid.to_mapping())
                self.assertFalse((app.registry_root/'journal'/operation.operation_id/'files').exists())
            snapshot=top/'snapshot.json';snapshot.write_bytes(canonical_bytes({'environment':'synthetic',
                'source':source.to_mapping(),'values':{**desired.values,CONTROLLED_CAPABILITY_KEY:'false'},
                'role_values':{k:v.to_mapping() for k,v in base.role_values.items()}}));snapshot.chmod(0o600)
            def cli(args,**kwargs):
                out=io.StringIO();err=io.StringIO()
                result=main(common+args,application_factory=factory,stdout=out,stderr=err,**kwargs)
                self.assertEqual(result,0,err.getvalue());return json.loads(out.getvalue())
            cli(['config','import','--snapshot',str(snapshot),'--revision','https'])
            self.assertEqual(app.store.read_revision('https').values['BROWSER_NGINX_TEMPLATE'],HTTPS_TEMPLATE)
            planpath=top/'plan.json'
            cli(['config','plan','--base-revision','http','--target-revision','https','--fields',*FIELDS,'--output',str(planpath)])
            envelope=json.loads(planpath.read_text());plan=app._config_plan_from_mapping(envelope['config_plan'])
            # Exercise the real apply re-read/rederive guard, with runtime IO
            # restricted to staging the normal publisher in this owned root.
            staged_operations=[]
            def isolated_apply(p, **_kwargs):
                result=app._publish_config_files(p,'stage')
                self.assertEqual(result.status,'PASS')
                staged_operations.append(p)
                return SimpleNamespace(as_dict=lambda: {'status':'STAGED'})
            with patch.object(app.engine,'apply',side_effect=isolated_apply):
                app.apply(envelope)
            operation=staged_operations[-1]
            second=factory(registry_root=registry,environment='synthetic',version_root=version)
            with patch.object(second,'_ensure_renderer',side_effect=AssertionError('must not restage')):
                result=second._publish_config_files(operation,'publish')
            self.assertEqual(result.status,'PASS')
            self.assertEqual(parse_env(version/'.env')['BROWSER_TRANSPORT_MODE'],'https')
            self.assertEqual(parse_env(version/'.env')['BROWSER_NGINX_TEMPLATE'],HTTPS_TEMPLATE)
            runtime_files=(version/'.env',version/'docker-compose.yml')
            before_return=[(p.read_bytes(),p.stat().st_ino,p.stat().st_mtime_ns) for p in runtime_files]
            self.assertEqual(second._publish_config_files(operation,'publish').status,'PASS')
            self.assertEqual(before_return,
                [(p.read_bytes(),p.stat().st_ino,p.stat().st_mtime_ns) for p in runtime_files])
            def finalize(operation):
                # The isolated engine seam omits its final journal write.
                # Record that fixture effect so subsequent public operations
                # consume the real approved_role_values provenance reader.
                app.store.publish(base_revision=operation.base_revision,
                                  revision=app.store.read_revision(operation.target_revision))
                journal=app.registry_root/'journal'/(operation.operation_id+'.json')
                journal.parent.mkdir(mode=0o700,exist_ok=True)
                journal.write_bytes(canonical_bytes({'status':'COMMITTED',
                    'operation_id':operation.operation_id,
                    'effect_completed':True,'plan':operation.as_dict()}))
                journal.chmod(0o600)
            finalize(operation)

            def import_values(name, values):
                path=top/(name+'.json')
                path.write_bytes(canonical_bytes({'environment':'synthetic','source':source.to_mapping(),
                    'values':{**values,CONTROLLED_CAPABILITY_KEY:'false'},
                    'role_values':{k:v.to_mapping() for k,v in base.role_values.items()}}));path.chmod(0o600)
                cli(['config','import','--snapshot',str(path),'--revision',name])

            def stage_publish(envelope):
                with patch.object(app.engine,'apply',side_effect=isolated_apply):app.apply(envelope)
                operation=staged_operations[-1]
                fresh=factory(registry_root=registry,environment='synthetic',version_root=version)
                self.assertEqual(fresh._publish_config_files(operation,'publish').status,'PASS')
                finalize(operation)

            # A normal follow-up retains the HTTPS consumer mode even though
            # the immutable stored baseline role facts still say HTTP.
            https_values=app.store.read_revision('https').values
            import_values('ordinary',{**https_values,'APP_LOG_LEVEL':'DEBUG'})
            next_plan=top/'ordinary-plan.json'
            cli(['config','plan','--base-revision','https','--target-revision','ordinary',
                 '--fields','APP_LOG_LEVEL','--output',str(next_plan)])
            stage_publish(json.loads(next_plan.read_text()))
            self.assertEqual(parse_env(version/'.env')['BROWSER_TRANSPORT_MODE'],'https')

            # The public wizard restores an unrelated observed field drift;
            # it gains no generated-field authorization and keeps HTTPS.
            observed=parse_env(version/'.env');observed['APP_LOG_LEVEL']='ERROR'
            from runtime_release.config import _render_env_text
            (version/'.env').write_bytes(_render_env_text(observed).encode())
            import_values('wizard-target',{**https_values,'APP_LOG_LEVEL':'INFO'})
            wizard=cli(['config','reconcile','--action-choice','restore','--fields',
                        'APP_LOG_LEVEL','--target-revision','wizard-target'])
            stage_publish(json.loads(Path(wizard['output_path']).read_text()))
            self.assertEqual(parse_env(version/'.env')['BROWSER_TRANSPORT_MODE'],'https')

            # Normal reverse migration is a second explicitly authorized mode
            # transition, not a template-only generated-field write.
            current=app.store.current().revision
            reverse_values={**app.store.read_revision(current).values,
                            **{key:base.values[key] for key in FIELDS}}
            import_values('reverse',reverse_values)
            reverse=top/'reverse-plan.json'
            cli(['config','plan','--base-revision',current,'--target-revision','reverse',
                 '--fields',*FIELDS,'--output',str(reverse)])
            stage_publish(json.loads(reverse.read_text()))
            self.assertEqual(parse_env(version/'.env')['BROWSER_TRANSPORT_MODE'],'http')
            self.assertEqual(parse_env(version/'.env')['BROWSER_NGINX_TEMPLATE'],HTTP_TEMPLATE)


if __name__ == "__main__":
    unittest.main()
