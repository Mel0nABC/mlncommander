# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from views.mlncommander_main_window import Window
from controls.actions import Actions
from pathlib import Path

import asyncio
import subprocess
import gettext
import yaml
import gi
import os

from gi.events import GLibEventLoopPolicy

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

# Configure gettext
APP_NAME = "mlncommander"
# Single source of truth for the version the application reports. The AppImage
# build names its artifact from `git describe`, but what the About window shows
# is this value, so a release only has to change it here.
APP_VERSION = "1.05"
APP_HOME = os.path.dirname(__file__)
LOCALE_DIR = os.path.join(APP_HOME, "locales")

# Initialice gettext
gettext.bindtextdomain(APP_NAME, LOCALE_DIR)
gettext.textdomain(APP_NAME)
_ = gettext.gettext


class App(Gtk.Application):

    def __init__(self):
        """
        Constructor
        """
        super().__init__(application_id="com.mel0n.mlncommander")
        # self._policy = GLibEventLoopPolicy()
        # self.loop = self._policy.new_event_loop()
        # asyncio.set_event_loop(self.loop)

        # Temporal solution, < 3.16 python version.
        asyncio.set_event_loop_policy(GLibEventLoopPolicy())
        self.window = None

    def do_activate(self) -> None:
        """
        Initializes the application when the run() method is executed
        """

        action = Actions()
        self.window = Window(self, action)
        action.set_parent(self.window)
        self.window.present()

        # For generate translation lenguaje_template.pot
        # self.generate_project_file_list()

        # Para actualizar el .po con el nunevo .pot
        # msgmerge --update en_US.po lenguaje_template.pot

    def generate_project_file_list(self):
        py_files = []
        project_path = Path(LOCALE_DIR).parent

        def iter_dir(path: Path):
            for item in path.iterdir():
                if item.is_dir():
                    if not item.name == "venv":
                        iter_dir(item)
                else:
                    if item.suffix == ".py":
                        py_files.append(str(item))

        iter_dir(project_path)

        subprocess.run(
            [
                "xgettext",
                "-o",
                f"{str(Path(LOCALE_DIR))}/lenguaje_template.pot",
            ]
            + py_files,
            check=True,
        )


def load_theme():
    """
    load theme from config file
    """
    CONFIG_FILE = Path(f"{Window.APP_USER_PATH}/config.yaml")
    try:

        # We open configuration and load the from your variable.
        with open(CONFIG_FILE, "r+") as config_file:
            data = yaml.safe_load(config_file)
            os.environ["GTK_THEME"] = data["THEME_NAME"]
            print(f"THEME NAME LOADED: {os.environ["GTK_THEME"]}")

    except Exception as e:
        print(f"ERROR ON LOADING THEME: {e}")


def main():
    app = App()
    app.run()


if __name__ == "__main__":
    load_theme()
    main()
