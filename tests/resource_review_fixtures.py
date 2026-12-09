"""资源审核用例的共同夹具：登记释放、意见文档、冻结时钟。不是宿主授权。"""
import datetime
from pathlib import Path

from agent_coop.resource_review import subject
from tests.resource_support import reference


class ResourceReviewFixtures:

    def setUp(self):
        super().setUp()
        self.register()
        self.release()

    def doc(self, **changes):
        original = self.base / f'opinion-{self.counter}.md'
        original.write_text('original independent opinion', encoding='utf-8')
        value = {'schema': 'resource-review-adapter/1', 'source_kind': 'manual-bootstrap',
                 'phase': 'pre', 'role': 'SPEC', 'reviewer_id': 'reviewer:SPEC',
                 'author_id': self.policy['author_id'], 'verdict': 'PASS',
                 'subject': subject(self.store.read(), self.row(), 'pre'),
                 'original': reference(original), 'valid_until': '2099-01-01T00:00:00Z'}
        value.update(changes)
        return self.document(f'adapter-{self.counter}', value)

    def _future(self, year):
        real = datetime
        class Future(real.datetime):
            @classmethod
            def now(cls, tz=None):
                return real.datetime(year, 1, 1, tzinfo=tz)
        return Future
