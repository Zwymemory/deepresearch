"""Registered acceptance fixture; actual process, not the product cache."""
import hashlib
import json
import sys
import unittest

STRATEGY = sys.argv[1]
assert STRATEGY in {"query_only", "scoped_revision"}

class Cache:
    def __init__(self):
        self.values = {}
        self.loads = 0

    def read(self, *, tenant="t1", project="p1", query="q1", permission="r1", body="v1", authorized=True):
        if STRATEGY == "scoped_revision" and not authorized:
            raise PermissionError("denied before cache access")
        source = hashlib.sha256(body.encode()).hexdigest()
        key = query if STRATEGY == "query_only" else (tenant, project, permission, source, query)
        if key not in self.values:
            self.loads += 1
            self.values[key] = body
        return self.values[key]

class CacheAcceptance(unittest.TestCase):
    def setUp(self):
        self.c = Cache()
        self.c.read()

    def test_same_conditions_reuse(self):
        self.assertEqual(self.c.read(), "v1")
        self.assertEqual(self.c.loads, 1)

    def test_project_isolation(self):
        self.assertEqual(self.c.read(project="p2", body="project2"), "project2")

    def test_tenant_isolation(self):
        self.assertEqual(self.c.read(tenant="t2", body="tenant2"), "tenant2")

    def test_source_change_invalidates(self):
        self.assertEqual(self.c.read(body="v2"), "v2")

    def test_permission_revision_invalidates(self):
        self.c.read(permission="r2")
        self.assertEqual(self.c.loads, 2)

    def test_denied_user_never_gets_cached_body(self):
        with self.assertRaises(PermissionError):
            self.c.read(authorized=False)

    def test_question_changes_do_not_reuse(self):
        self.c.read(query="q2")
        self.assertEqual(self.c.loads, 2)

    def test_unrelated_source_update_preserves_this_entry(self):
        self.c.read(query="other", body="unrelated-v2")
        count = self.c.loads
        self.assertEqual(self.c.read(), "v1")
        self.assertEqual(self.c.loads, count)

if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CacheAcceptance)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(json.dumps({"strategy": STRATEGY, "tests": result.testsRun, "failures": len(result.failures),
                      "errors": len(result.errors), "failedTests": [t.id() for t, _ in result.failures],
                      "scope": "isolated synthetic cache fixture, not production cache"}))
    sys.exit(0 if result.wasSuccessful() else 1)
