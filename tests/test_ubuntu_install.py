from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from tools.install_ubuntu import PORTS, nginx_configs, read_plan, systemd_unit


class UbuntuInstallTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "deploy.json"
        self.group = {"name": "测试群", "wechat_id": "fixture@chatroom", "region": "Macau"}
        self.inputs = {"ledger_domain": "Ledger.Example.test", "worker_domain": "worker.example.test",
                       "robot_account": "wxid_fixture", "groups": [self.group]}

    def plan(self, **changes):
        self.config.write_text(json.dumps(self.inputs | changes, ensure_ascii=False), encoding="utf-8")
        return read_plan(self.config)

    def test_deploy_plan_normalizes_domains_and_keeps_group_order(self):
        extra = {"name": "测试群2", "wechat_id": "other@chatroom", "region": "HK", "query_user": "wxid_reader"}
        plan, key = self.plan(groups=[self.group, extra], ports={"worker": 18870})
        self.assertEqual(plan["ledger_domain"], "ledger.example.test")
        self.assertEqual(plan["ports"], PORTS | {"worker":18870})
        self.assertEqual([row["wechat_id"] for row in plan["groups"]], ["fixture@chatroom", "other@chatroom"])
        self.assertEqual(plan["groups"][1]["query_user"], "wxid_reader")
        self.assertIsNone(key)

    def test_deploy_plan_rejects_shared_sites_duplicates_and_invalid_ports(self):
        invalid = (
            {"worker_domain":"ledger.example.test"},
            {"ledger_domain":"https://ledger.example.test/"},
            {"groups":[self.group,self.group | {"name":"另一个群"}]},
            {"groups":[self.group | {"wechat_id":"not-a-group"}]},
            {"ports":{"portal": PORTS["dashboard"]}},
            {"ports":{"worker": True}},
        )
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plan(**change)

    def test_proxy_and_unit_templates_keep_admin_local(self):
        portal, worker = nginx_configs(PORTS | {"worker":18870})
        self.assertIn("proxy_set_header Origin $http_origin;", portal)
        for config in (portal,worker):
            self.assertIn("proxy_ssl_verify on;", config)
            self.assertNotIn(":8765", config)
        self.assertIn("https://127.0.0.1:18870", worker)
        self.assertIn("location / { return 404; }", worker)
        self.assertIn("/v1/updates/windows/", worker)
        self.assertIn("User=sixcount", systemd_unit())
        self.assertIn("KillMode=control-group", systemd_unit())
