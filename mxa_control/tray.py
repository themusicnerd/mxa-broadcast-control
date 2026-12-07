"""System-tray / menu-bar icon (Windows, macOS, Linux desktops). Needs pystray + Pillow."""
import webbrowser


def make_icon(size=256):
    """Dark round mic with a red and a blue LED segment."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = size * 0.04
    d.ellipse([pad, pad, size - pad, size - pad], fill=(28, 31, 38, 255), outline=(90, 96, 110, 255),
              width=max(1, size // 64))
    w = max(2, size // 9)
    box = [size * 0.17, size * 0.17, size * 0.83, size * 0.83]
    d.arc(box, 0, 360, fill=(55, 60, 72, 255), width=w)
    d.arc(box, 200, 290, fill=(235, 60, 60, 255), width=w)   # beam A - red
    d.arc(box, 20, 110, fill=(60, 140, 255, 255), width=w)   # beam B - blue
    c = size / 2
    r = size * 0.07
    d.ellipse([c - r, c - r, c + r, c + r], fill=(200, 205, 215, 255))
    return img


def run(app, title="MXA Broadcast Control"):
    """Blocks until Quit. Must be called on the main thread (required on macOS)."""
    import pystray

    def open_page(icon=None, item=None):
        webbrowser.open(app.url())

    def open_settings(icon=None, item=None):
        webbrowser.open(app.url() + "#app-settings")

    def quit_app(icon, item):
        icon.stop()
        app.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open control page", open_page, default=True),
        pystray.MenuItem(lambda item: f"Web port: {app.port}  (change...)", open_settings),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", quit_app),
    )
    icon = pystray.Icon("mxa-broadcast-control", make_icon(64), title, menu)
    app.on_port_change = lambda port: icon.update_menu()
    icon.run()
