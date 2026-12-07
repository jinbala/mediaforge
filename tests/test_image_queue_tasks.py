import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from mediaforge.orchestrator import recolor_tasks, style_unify_tasks


@pytest.mark.parametrize("kind", ["recolor", "style"])
def test_image_queue_uses_database_engine_on_each_task_loop(monkeypatch, kind):
    job = uuid4()
    asset = str(uuid4())
    if kind == "recolor":
        module = recolor_tasks
        store_name = "RecolorStore"
        runner_name = "generate_version"
        queue_item = job
        task = module.process_version
        task_args = [str(job)]
        runner_args = [job]
    else:
        module = style_unify_tasks
        store_name = "StyleUnifyStore"
        runner_name = "_process"
        queue_item = (job, asset, 1)
        task = module.process_item
        task_args = [str(job), asset, 1]
        runner_args = [job, asset, 1]

    used_loops = []

    def get_engine():
        loop = asyncio.get_running_loop()
        used_loops.append(loop)
        return loop

    class LoopBoundStore:
        def __init__(self, engine):
            self.loop = engine

        async def recover_queue(self):
            assert self.loop is asyncio.get_running_loop()
            return [queue_item]

    async def process(store, *args):
        assert store.loop is asyncio.get_running_loop()
        assert list(args) == runner_args

    publish = Mock()
    runner = AsyncMock(side_effect=process)
    monkeypatch.setattr(module, "get_engine", get_engine)
    monkeypatch.setattr(module, store_name, LoopBoundStore)
    monkeypatch.setattr(module, runner_name, runner)
    monkeypatch.setattr(task, "apply_async", publish)

    for _ in range(2):
        assert module.dispatch_queued.run() == 1
        task.run(*task_args)

    assert publish.call_count == runner.await_count == 2
    publish.assert_called_with(args=task_args, expires=110)
    assert len(set(used_loops)) == 4
    assert all(loop.is_closed() for loop in used_loops)
