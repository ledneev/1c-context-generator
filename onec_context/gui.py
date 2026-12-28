"""Optional Windows desktop launcher. The command-line tool does not import Qt."""

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="onec-context-gui", description="Контекст для ИИ и локальная база знаний Markdown."
    )
    parser.add_argument("--demo", action="store_true", help="показать пример без файлов и 1С")
    options = parser.parse_args(argv)
    try:
        from PySide6.QtWidgets import QApplication

        from .gui_window import Services, Window, example
    except ImportError:
        message = (
            "Не удалось загрузить компоненты окна. Установите пакет с вариантом [gui] "
            "в выбранном окружении Python. Подробности в docs/GUI.md."
        )
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        elif os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "1C Context Generator", 16)
        return 1

    app = QApplication(["onec-context-gui"])
    app.setApplicationName("1C Context Generator")
    if options.demo:
        services = example()
    else:
        from . import discovery, workflow

        services = Services(discovery.discover, workflow.preview, workflow.execute, workflow.reveal)
    window = Window(services, demo=options.demo)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
