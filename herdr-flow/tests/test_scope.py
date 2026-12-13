"""scope.py: glob 일치·겹침·포함 판정."""
import unittest

import support  # noqa: F401
from hflow import scope


class NormalizeTest(unittest.TestCase):
    def test_normalize_scope(self):
        self.assertEqual(scope.normalize_scope(['./src\\auth/**', 'tests/', 'src/auth/**']),
                         ['src/auth/**', 'tests/**'])

    def test_rejects_bad_scope(self):
        for bad in (['/etc/passwd'], ['C:/x'], ['..'], ['a/../b'], [''], [], 'src/**', [3]):
            with self.assertRaises(scope.ScopeError, msg=repr(bad)):
                scope.normalize_scope(bad)


class MatchTest(unittest.TestCase):
    def test_matches(self):
        cases = [
            ('src/auth/**', 'src/auth/a.ts', True),
            ('src/auth/**', 'src/auth/x/y/z.ts', True),
            ('src/auth/**', 'src/authz/a.ts', False),
            ('src/auth/**', 'src/a.ts', False),
            ('src/*.ts', 'src/a.ts', True),
            ('src/*.ts', 'src/x/a.ts', False),
            ('**/*.py', 'a.py', True),
            ('**/*.py', 'a/b/c.py', True),
            ('**/*.py', 'a/b/c.pyc', False),
            ('a/**/z', 'a/z', True),
            ('a/**/z', 'a/b/c/z', True),
            ('src/a?.ts', 'src/ab.ts', True),
            ('src/a?.ts', 'src/a.ts', False),
            ('src/[ab].ts', 'src/a.ts', True),
            ('src/[ab].ts', 'src/c.ts', False),
            ('src/[!ab].ts', 'src/c.ts', True),
            ('src/[a-c].ts', 'src/b.ts', True),
            ('README.md', 'README.md', True),
            ('README.md', 'docs/README.md', False),
            ('src/auth/', 'src/auth/a.ts', True),
        ]
        for pattern, path, expected in cases:
            self.assertEqual(scope.matches(pattern, path), expected, '%s ~ %s' % (pattern, path))

    def test_path_normalization_and_unsafe_paths(self):
        self.assertTrue(scope.matches('src/**', 'src\\a.ts'))
        self.assertTrue(scope.matches('src/**', './src/a.ts'))
        self.assertFalse(scope.matches('**', '../outside.txt'))
        self.assertFalse(scope.matches('**', '/abs/path'))

    def test_uncovered(self):
        paths = ['src/a.ts', 'tests/a.ts', 'docs/x.md']
        self.assertEqual(scope.uncovered(paths, ['src/**', 'tests/**']), ['docs/x.md'])
        self.assertEqual(scope.uncovered([], ['src/**']), [])


class OverlapTest(unittest.TestCase):
    def test_overlaps(self):
        cases = [
            (['src/auth/**'], ['src/auth/a.ts'], True),
            (['src/auth/**'], ['src/api/**'], False),
            (['src/**'], ['src/auth/**'], True),
            (['src/*.ts'], ['src/a*.ts'], True),
            (['src/*.ts'], ['src/*.py'], False),
            (['src/*.ts'], ['src/x/*.ts'], False),
            (['**/*.ts'], ['src/a.ts'], True),
            (['**/*.ts'], ['src/a.py'], False),
            (['a/**/c'], ['a/b/**'], True),
            (['a/**/c'], ['b/**'], False),
            (['src/a?.ts'], ['src/ab.ts'], True),
            (['src/a?.ts'], ['src/abc.ts'], False),
            (['src/[ab].ts'], ['src/[bc].ts'], True),
            (['src/[ab].ts'], ['src/[cd].ts'], False),
            (['src/[!a].ts'], ['src/a.ts'], False),
            (['src/[!a].ts'], ['src/b.ts'], True),
            (['x/**', 'src/a.ts'], ['y/**', 'src/**'], True),
            (['x/**'], ['y/**'], False),
            (['src/A.ts'], ['src/a.ts'], True),  # 대소문자 구분 안 함(Windows 파일시스템)
            (['src/*'], ['src/**'], True),
            (['a/*/c.ts'], ['a/b/*.ts'], True),
        ]
        for a, b, expected in cases:
            self.assertEqual(scope.overlaps(a, b), expected, '%s ~ %s' % (a, b))
            self.assertEqual(scope.overlaps(b, a), expected, '(역) %s ~ %s' % (b, a))

    def test_star_does_not_match_empty_segment(self):
        self.assertFalse(scope.patterns_overlap('a/*', 'a'))
        self.assertTrue(scope.patterns_overlap('a/**', 'a'))


class CoversTest(unittest.TestCase):
    def test_covers(self):
        cases = [
            (['src/**'], ['src/auth/a.ts'], True),
            (['src/**'], ['src/auth/**'], True),
            (['src/auth/**'], ['src/**'], False),
            (['src/*.ts'], ['src/a.ts'], True),
            (['src/*.ts'], ['src/a*.ts'], True),
            (['src/a*.ts'], ['src/*.ts'], False),
            (['**/*.py'], ['a/b/c.py'], True),
            (['**/*.py'], ['a/b/*.py'], True),
            (['src/**', 'tests/**'], ['src/a/**', 'tests/b.py'], True),
            (['src/**', 'tests/**'], ['src/a/**', 'docs/b.py'], False),
            (['src/?.ts'], ['src/a.ts'], True),
            (['src/?.ts'], ['src/ab.ts'], False),
            (['src/[a-c].ts'], ['src/[ab].ts'], True),
            (['src/[ab].ts'], ['src/[a-c].ts'], False),
            (['src/[!x].ts'], ['src/a.ts'], True),
            (['src/[!a].ts'], ['src/a.ts'], False),
            (['src/*'], ['src/**'], False),
        ]
        for outer, inner, expected in cases:
            self.assertEqual(scope.covers(outer, inner), expected, '%s ⊇ %s' % (outer, inner))


if __name__ == '__main__':
    unittest.main()
