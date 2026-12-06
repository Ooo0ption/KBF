"""Do not disguise missing local budget context as an incompatible API."""
import sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from core import kbf
from response_observation import observe_response
class StrategyExecutionFailures(unittest.TestCase):
 def test_internal_error_fails_immediately_without_retries(self):
  with patch.object(kbf.requests,'post',side_effect=RuntimeError('network_without_budget')) as post,patch.object(kbf.time,'sleep') as sleep:
   with self.assertRaisesRegex(RuntimeError,'network_without_budget'):
    kbf.discover_thinking_strategy('anthropic-messages','fixture','https://fixture.invalid','synthetic',strategies=('thinking_disabled','bare'),inspect_response=observe_response)
   self.assertEqual(post.call_count,1);sleep.assert_not_called()
if __name__=='__main__':unittest.main()
