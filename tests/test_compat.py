"""The stand-in for ``asyncio.timeout`` on Python 3.10 (``src/compat.py``).

Run on whatever Python runs the suite, against the class itself, and — wherever
the interpreter has one — against the stdlib's, scenario by scenario: the
stand-in is right when the two cannot be told apart.
"""
import asyncio
import concurrent.futures
import os
import subprocess
import sys

import pytest

from src import compat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

IMPLEMENTATIONS = [pytest.param(compat.timeout, id="stand-in")]
if hasattr(asyncio, "timeout") and not compat.NEEDED:
    IMPLEMENTATIONS.append(pytest.param(asyncio.timeout, id="stdlib"))


def run(coroutine_function):
    """Run it in a task that counts, as every task does on 3.10."""
    async def outer():
        loop = asyncio.get_running_loop()
        loop.set_task_factory(
            lambda the_loop, coro, **kw: compat.CountingTask(coro, loop=the_loop, **kw))
        return await asyncio.wait_for(loop.create_task(coroutine_function()), 10)
    return asyncio.run(outer())


@pytest.mark.parametrize("timeout", IMPLEMENTATIONS)
class TestTimeout:
    def test_a_wait_that_is_too_long_raises_the_builtin(self, timeout):
        async def scenario():
            with pytest.raises(TimeoutError):
                async with timeout(0.01) as bound:
                    await asyncio.sleep(5)
            assert bound.expired()
            # The cancellation was consumed: this task is still a usable one.
            await asyncio.sleep(0)
            return asyncio.current_task().cancelling()
        assert run(scenario) == 0

    def test_a_wait_that_is_short_enough_does_nothing(self, timeout):
        async def scenario():
            async with timeout(0.02) as bound:
                value = await asyncio.sleep(0, "done")
            await asyncio.sleep(0.05)          # its timer must be gone
            return value, bound.expired()
        assert run(scenario) == ("done", False)

    def test_none_never_expires(self, timeout):
        async def scenario():
            async with timeout(None) as bound:
                await asyncio.sleep(0.02)
            return bound.when(), bound.expired()
        assert run(scenario) == (None, False)

    def test_zero_expires_at_the_first_wait(self, timeout):
        async def scenario():
            with pytest.raises(TimeoutError):
                async with timeout(0):
                    await asyncio.sleep(5)
        run(scenario)

    def test_an_error_inside_is_not_a_timeout(self, timeout):
        async def scenario():
            with pytest.raises(KeyError):
                async with timeout(1):
                    raise KeyError("mine")
        run(scenario)

    def test_the_inner_one_expires_alone(self, timeout):
        async def scenario():
            async with timeout(5) as outer:
                with pytest.raises(TimeoutError):
                    async with timeout(0.01):
                        await asyncio.sleep(5)
                await asyncio.sleep(0)
            return outer.expired()
        assert run(scenario) is False

    def test_the_outer_one_goes_through_the_inner_one(self, timeout):
        """What is caught inside must be a cancellation, not a timeout of the
        inner bound, which still had time."""
        async def scenario():
            seen = []
            with pytest.raises(TimeoutError):
                async with timeout(0.01) as outer:
                    try:
                        async with timeout(5) as inner:
                            await asyncio.sleep(5)
                    except BaseException as exc:
                        seen.append(type(exc))
                        raise
            return seen, outer.expired(), inner.expired()
        assert run(scenario) == ([asyncio.CancelledError], True, False)

    def test_both_expire_together(self, timeout):
        async def scenario():
            with pytest.raises(TimeoutError):
                async with timeout(0) as outer:
                    async with timeout(0) as inner:
                        await asyncio.sleep(5)
            return outer.expired(), inner.expired()
        assert run(scenario) == (True, True)

    def test_a_cancellation_from_outside_stays_one(self, timeout):
        async def scenario():
            async def victim():
                async with timeout(5):
                    await asyncio.sleep(5)
            task = asyncio.ensure_future(victim())
            await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        run(scenario)

    @pytest.mark.parametrize("cancel_first", [False, True])
    def test_a_cancellation_beside_the_timer_is_never_lost(self, timeout,
                                                          cancel_first):
        """Both in one pass of the loop, in either order. Answering "timeout"
        here is a stop request that vanished, and a task that never ends."""
        async def scenario():
            async def victim(bound_box):
                async with timeout(None) as bound:
                    bound_box.append(bound)
                    await asyncio.sleep(5)
            box = []
            task = asyncio.ensure_future(victim(box))
            await asyncio.sleep(0.01)
            loop = asyncio.get_running_loop()
            if cancel_first:
                task.cancel()
                box[0].reschedule(loop.time())
            else:
                box[0].reschedule(loop.time())
                loop.call_soon(task.cancel)
            with pytest.raises(asyncio.CancelledError):
                await task
        run(scenario)

    def test_a_cancellation_during_a_slow_cleanup_is_never_lost(self, timeout):
        async def scenario():
            async def slow():
                try:
                    await asyncio.sleep(5)
                finally:
                    await asyncio.sleep(0.05)

            async def victim():
                async with timeout(0.01):
                    await asyncio.ensure_future(slow())
            task = asyncio.ensure_future(victim())
            await asyncio.sleep(0.03)          # expired, still cleaning up
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        run(scenario)

    def test_it_can_be_moved_later_and_sooner(self, timeout):
        async def scenario():
            loop = asyncio.get_running_loop()
            async with timeout(0.02) as bound:
                bound.reschedule(loop.time() + 5)
                await asyncio.sleep(0.05)
            assert not bound.expired()
            with pytest.raises(TimeoutError):
                async with timeout(5) as bound:
                    bound.reschedule(loop.time() + 0.01)
                    assert bound.when() <= loop.time() + 0.01
                    await asyncio.sleep(5)
            with pytest.raises(RuntimeError):
                bound.reschedule(None)
        run(scenario)

    def test_it_is_entered_once(self, timeout):
        async def scenario():
            bound = timeout(1)
            async with bound:
                pass
            with pytest.raises(RuntimeError):
                async with bound:
                    pass
        run(scenario)


class TestInstalled:
    def test_the_package_installs_it_before_anything_else(self):
        source = open(os.path.join(ROOT, "src", "__init__.py")).read()
        imports = [line for line in source.splitlines()
                   if line.startswith(("import ", "from "))]
        assert imports[0].startswith("from . import compat")

    def test_every_timeout_error_is_the_builtin(self):
        assert asyncio.TimeoutError is TimeoutError
        assert concurrent.futures.TimeoutError is TimeoutError

        async def scenario():
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.sleep(5), 0.01)
        asyncio.run(scenario())

    def test_install_fills_in_what_an_older_asyncio_lacks(self):
        """On a child interpreter made to look like 3.10, so what it replaces
        does not leak into this one."""
        code = (
            "import asyncio, sys, importlib.util\n"
            "for name in ('timeout', 'timeout_at', 'Timeout'):\n"
            "    vars(asyncio).pop(name, None)\n"
            "asyncio.TimeoutError = asyncio.exceptions.TimeoutError = type('Old', (Exception,), {})\n"
            "sys.version_info = (3, 10, 12, 'final', 0)\n"
            "spec = importlib.util.spec_from_file_location('compat', sys.argv[1])\n"
            "compat = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(compat)\n"
            "async def main():\n"
            "    assert isinstance(asyncio.current_task(), compat.CountingTask)\n"
            "    try:\n"
            "        async with asyncio.timeout(0.01):\n"
            "            await asyncio.sleep(5)\n"
            "    except TimeoutError:\n"
            "        print('bounded')\n"
            "    try:\n"
            "        await asyncio.wait_for(asyncio.sleep(5), 0.01)\n"
            "    except TimeoutError:\n"
            "        print('one error')\n"
            "assert asyncio.TimeoutError is TimeoutError\n"
            "asyncio.run(main())\n")
        result = subprocess.run(
            [sys.executable, "-c", code, os.path.join(ROOT, "src", "compat.py")],
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        assert result.stdout.split("\n")[0] == "bounded"
        assert "one error" in result.stdout
