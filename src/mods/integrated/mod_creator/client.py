"""Reversible Mod-menu extension. No server or gameplay patches."""

from src.mods import ClientModContext

import weakref

from src.client.GUI.button import Button
from src.client.GUI.mods_menu import ModsMenu

from .creator_gui import CreateModMenu
from .i18n import tr


def load(ctx: ClientModContext) -> None:
    buttons = weakref.WeakKeyDictionary()

    def open_creator(menu):
        if menu.in_world or menu.service.busy:
            return
        gui = CreateModMenu(menu.render, menu)
        menu.render.close_gui(menu)
        menu.render.show_gui(gui)

    def layout(next_call, menu):
        # Also handles the already-open ModsMenu in which this Mod was enabled.
        if menu not in buttons:
            menu_ref = weakref.ref(menu)
            button = Button(tr(menu.render, "new"), lambda: open_creator(menu_ref()) if menu_ref() else None)
            buttons[menu] = button
            menu.buttons.insert(max(0, len(menu.buttons) - 1), button)
        button = buttons[menu]
        button.text = tr(menu.render, "new")
        result = next_call(menu)
        button.enabled = not menu.in_world and not menu.service.busy
        return result

    def remove_buttons():
        for menu, button in list(buttons.items()):
            if button in menu.buttons:
                menu.buttons.remove(button)
        buttons.clear()

    ctx.action(lambda: None, remove_buttons)
    ctx.patches.wrap(ModsMenu, "layout", layout)


def unload(ctx: ClientModContext) -> None:
    pass
