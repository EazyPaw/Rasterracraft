from src.client.resources_manager import transkey


def tr(render, key, *args):
    return transkey("modCreator." + key, *args, client=render.client)
