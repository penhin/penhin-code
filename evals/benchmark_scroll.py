"""Offline transcript drag and redraw benchmark using prompt_toolkit's screen."""

from statistics import median
from time import perf_counter

from prompt_toolkit.application import create_app_session, set_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen, WritePosition
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import DummyOutput

from penhin_code.cli.ui import TerminalInterface


def benchmark(turns):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        terminal = TerminalInterface(lambda _: None)
        window = terminal.output

        def draw():
            terminal.app.render_counter += 1
            window.write_to_screen(Screen(), MouseHandlers(), WritePosition(0, 0, 95, 28), "", True, None)

        def drag(kind, row):
            window.scrollbar._mouse_handler(MouseEvent(Point(0, row), kind, MouseButton.LEFT, frozenset()))

        try:
            for i in range(turns):
                terminal.add_message("user", "You", f"Please review project changes {i} and explain the steps.")
                terminal.add_message("agent", "Penhin", (
                    f"## 第 {i} 个任务\n\n**Results** for task {i}, review `example.py`.\n"
                    f"- 已完成 {i} 次检查\n- 可以在 src/cli/ui.py 中查看结果\n\n"
                    f"```python\ndef count_{i}(n):\n    return n + {i}\n```"
                ))
            with set_app(terminal.app):
                start = perf_counter()
                draw()
                cold = perf_counter() - start
                rows = window.render_info.content_height
                drag(MouseEventType.MOUSE_DOWN, 4)
                moves, positions = [], []
                for i in range(10):
                    start = perf_counter()
                    drag(MouseEventType.MOUSE_MOVE, 2 + (i * 7) % 24)
                    draw()
                    moves.append(perf_counter() - start)
                    positions.append(window.vertical_scroll)
                drag(MouseEventType.MOUSE_UP, 24)
                assert max(positions) - min(positions) > rows // 2
                stream = terminal.start_stream("Penhin")
                frames = []
                for _ in range(4):
                    stream.write("Here is a test.\n")
                    start = perf_counter()
                    draw()
                    frames.append(perf_counter() - start)
                    assert window.vertical_scroll == positions[-1]
                print(f"{turns} turns, {rows} rows, first draw {cold * 1000:.2f} ms, "
                      f"median drag + draw {median(moves) * 1000:.2f} ms, "
                      f"median streaming redraw {median(frames) * 1000:.2f} ms")
        finally:
            terminal.close()


if __name__ == "__main__":
    for count in (200, 1000):
        benchmark(count)
