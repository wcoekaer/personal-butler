"""The accessories in Apple Home keep running for as long as Jarvis does."""
import asyncio
import gc
import unittest

import jarvis


class KeepsRunning(unittest.IsolatedAsyncioTestCase):
    async def test_every_accessory_survives_the_garbage_collector(self):
        """asyncio itself holds a task only weakly, and one that waits for an event nobody else knows of is garbage."""
        running = set()

        def accessory(name):
            async def serve():
                running.add(name)
                try:
                    await asyncio.Event().wait()
                finally:
                    running.discard(name)
            return serve

        names = ["switches", "garage door", "car outlet"]
        before = asyncio.all_tasks()
        jarvis.start_accessories([(accessory(name), name) for name in names])
        await asyncio.sleep(0)
        self.assertEqual(running, set(names))
        gc.collect()
        self.assertEqual(running, set(names))

        for task in asyncio.all_tasks() - before:
            task.cancel()


if __name__ == "__main__":
    unittest.main()
