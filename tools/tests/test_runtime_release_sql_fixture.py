"""Synthetic SQLAlchemy external DB seam for the original H code.

No H parser, schema decision, gate result or runtime file is substituted.
Reflection/query results describe a synthetic backend 0024 and gateway 0003.
"""
import json
import os
import sys
import types as modules
from pathlib import Path


def install(config_path):
    config = json.loads(Path(config_path).read_bytes())
    role = os.environ.get('FE012_21_HOST_ROLE')
    trace = Path(config['trace'])
    class Integer: pass
    class Boolean: pass
    class JSON: pass
    class DATETIME:
        def __init__(self): self.fsp = 6
    class TINYINT:
        def __init__(self): self.display_width, self.unsigned = 1, False
    class String:
        def __init__(self, length): self.length = length
    schema = {
        'proxmox_refresh_control': 'id enabled owner_hash claim_until heartbeat_at circuit_until consecutive_failures time_block pending_instance_id pending_generation pending_owner_hash pending_binding_revision pending_binding_hash pending_deadline runtime_reported_at runtime_capability_enabled runtime_report_version runtime_report'.split(),
        'audit_logs': 'actor_user_id action object_type result source_ip change_summary occurred_at'.split(),
        'remote_sessions': 'lease_id connect_event_id disconnect_event_id connection_id launch_reference ticket_digest browser_session_digest release_generation release_binding_fingerprint'.split(),
        'guacamole_event_receipts': 'event_id event_type lease_id launch_reference connection_id guacamole_session_id ticket_digest browser_session_digest canonicalization_version payload_sha256 status result_http_status result_code remote_session_id accepted_release_generation witness_recorded_at created_at committed_at'.split(),
        'gateway_event_outbox': 'ticket_digest browser_session_digest last_error_code last_error_http_status status last_error_class'.split()}
    indexes = {
        'remote_sessions': [
            ('uq_remote_sessions_connect_event_id', ['connect_event_id'], True),
            ('uq_remote_sessions_disconnect_event_id', ['disconnect_event_id'], True),
            ('ix_remote_sessions_remote_event_identity', ['lease_id', 'launch_reference'], False)],
        'guacamole_event_receipts': [
            ('uq_guacamole_event_receipts_semantic', ['event_type', 'lease_id', 'launch_reference', 'guacamole_session_id'], True),
            ('ix_guacamole_event_receipts_terminal', ['event_type', 'status', 'committed_at'], False)]}
    class Inspector:
        def has_table(self, table): return table in schema and table != config.get('missing_table')
        def get_columns(self, table):
            result = []
            for name in schema[table]:
                typed = {'runtime_reported_at': DATETIME, 'runtime_capability_enabled': Boolean,
                         'runtime_report_version': Integer, 'runtime_report': JSON}.get(name)
                value = typed() if typed else String(64 if name == 'last_error_class' else 16)
                result.append({'name': name, 'type': value, 'nullable': True, 'default': None})
            return result
        def get_indexes(self, table):
            return [{'name': name, 'column_names': columns, 'unique': unique}
                    for name, columns, unique in indexes.get(table, [])]
        def get_unique_constraints(self, table): return []
    class Result:
        def __init__(self, query): self.query = query
        def scalars(self):
            return [config.get('backend_revision', '20261003_0024') if role == 'backend'
                    else config.get('gateway_revision', '0003_fe01221_event_contract')]
        def scalar_one(self): return 1 if 'proxmox_refresh_control' in self.query else 0
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query):
            with trace.open('a') as stream:
                stream.write(json.dumps({'role': role, 'url': os.environ.get('FE012_21_HOST_DATABASE_URL'),
                                         'query': query}) + '\n')
            return Result(query)
    class Engine:
        def begin(self): return Connection()
    sqlalchemy = modules.ModuleType('sqlalchemy')
    sqlalchemy.create_engine = lambda *args, **kwargs: Engine()
    sqlalchemy.inspect = lambda connection: Inspector()
    sqlalchemy.text = lambda query: query
    sqlalchemy.types = modules.SimpleNamespace(Boolean=Boolean, Integer=Integer, INTEGER=Integer, JSON=JSON)
    module_map = {'sqlalchemy': sqlalchemy, 'sqlalchemy.dialects': modules.ModuleType('sqlalchemy.dialects'),
                  'sqlalchemy.engine': modules.ModuleType('sqlalchemy.engine'),
                  'sqlalchemy.engine.reflection': modules.ModuleType('sqlalchemy.engine.reflection'),
                  'sqlalchemy.orm': modules.ModuleType('sqlalchemy.orm')}
    module_map['sqlalchemy.dialects'].mysql = modules.SimpleNamespace(DATETIME=DATETIME, TINYINT=TINYINT, INTEGER=Integer, JSON=JSON)
    module_map['sqlalchemy.engine'].Connection = Connection
    module_map['sqlalchemy.engine.reflection'].Inspector = Inspector
    module_map['sqlalchemy.orm'].Session = Connection
    sys.modules.update(module_map)
