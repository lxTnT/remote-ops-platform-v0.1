"""Public bootstrap rejects D122-only renewal on ordinary registration resume."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication
from runtime_release.cli import main
from runtime_release.core import canonical_bytes


class RegistrationRenewalGuardTests(unittest.TestCase):
    def test_public_route_rejects_renewal_without_delegate_and_preserves_plain_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);root.chmod(0o700)
            env=root/'synthetic';env.mkdir(mode=0o700)
            journals=env/'journal';journals.mkdir(mode=0o700)
            operation='11111111-1111-1111-1111-111111111111'
            path=journals/(operation+'.json')
            raw=canonical_bytes({'kind':'legacy-register','operation_id':operation,
                                 'status':'UNKNOWN','phase':'PUBLISHING'})
            path.write_bytes(raw);path.chmod(0o600)
            argv=['--registry-root',str(root),'--environment','synthetic',
                  'deploy','resume','--operation-id',operation]
            with patch('runtime_release.legacy.LegacyRegistration') as delegate:
                out,err=io.StringIO(),io.StringIO()
                code=main([*argv,'--maintenance-approval',str(root/'not-read.json')],
                          application_factory=RuntimeApplication,stdout=out,stderr=err)
                self.assertEqual(code,1)
                self.assertEqual(json.loads(err.getvalue())['code'],'SUPERSESSION_MAINTENANCE_INVALID')
                delegate.assert_not_called()
                self.assertEqual(path.read_bytes(),raw)
                delegate.return_value.resume.return_value={'status':'REGISTERED','operation_id':operation}
                out,err=io.StringIO(),io.StringIO()
                code=main(argv,application_factory=RuntimeApplication,stdout=out,stderr=err)
                self.assertEqual(code,0,err.getvalue())
                delegate.return_value.resume.assert_called_once_with(operation)
                self.assertEqual(path.read_bytes(),raw)


if __name__=='__main__':
    unittest.main()
