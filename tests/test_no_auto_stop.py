import unittest, unittest.mock as m
import oc_servers as oc
class NoAutomaticStopTests(unittest.TestCase):
 def test_all_slots_allowed(self): self.assertEqual(oc.MAX_RUNNING,5)
 def test_opening_slot_never_evicts_on_limit(self):
  h=m.Mock();h.headers={}
  with m.patch.object(oc,'_port_open',return_value=False),m.patch.object(oc,'start',return_value=(False,{'error':'limit'})),m.patch.object(oc,'stop') as stop,m.patch.object(oc,'_send_plain'):
   self.assertTrue(oc.proxy(h,5));stop.assert_not_called()
 def test_closing_connections_does_not_stop_process(self):
  self.assertNotIn('_lru_victim',oc.__dict__)
  with open(oc.__file__,encoding='utf-8') as f:s=f.read()
  self.assertNotIn('stop(victim)',s)
if __name__=='__main__':unittest.main()
