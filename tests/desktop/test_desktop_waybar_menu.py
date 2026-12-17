# pocketarch-waybar 0001: a right click on a window's button in the taskbar of the desktop's bar
# (over VNC or on a TV) opens a menu to minimize the window (while it is not minimized) or close
# it. The bar's config (pocketarch-desktop) asks for it and gives the labels, which the session
# fills in in the phone's language.
#
# Task::show_menu runs here as the patch adds it, compiled against jsoncpp with stand-ins for
# gtkmm's menu and the task's protocol calls.

import json
import re
import subprocess

import pytest

from conftest import PKG, compile_c

WAYBAR = PKG / "pocketarch-waybar"
DESK = PKG / "pocketarch-desktop"
PATCH = next(WAYBAR.glob("0001-taskbar-*.patch"))


def file_diff(name):
    text = PATCH.read_text()
    start = text.index(f"diff --git a/{name} ")
    end = text.find("\ndiff --git ", start + 1)
    return text[start:end + 1 if end > 0 else None]


def added(name):
    return "\n".join(l[1:] for l in file_diff(name).splitlines()
                     if l.startswith("+") and not l.startswith("+++"))


def show_menu():
    text = added("src/modules/wlr/taskbar.cpp")
    start = text.index("void Task::show_menu(")
    return text[start:text.index("\n}\n", start) + 3]


HARNESS = r"""
#include <json/json.h>
#include <cstdio>
#include <functional>
#include <memory>
#include <string>
#include <vector>

struct GdkEventButton { int button; };
typedef struct _GdkEvent GdkEvent;

/* gtkmm's menu, as far as show_menu uses it */
namespace Gtk {
struct StyleContext {
  void add_class(const std::string& name) { std::printf("class %s\n", name.c_str()); }
};
struct Signal {
  std::function<void()> handler;
  void connect(std::function<void()> f) { handler = f; }
};
struct Widget {
  virtual ~Widget() = default;
};
struct MenuItem : Widget {
  std::string label;
  Signal activate;
  explicit MenuItem(const std::string& l) : label(l) {}
  Signal& signal_activate() { return activate; }
};
template <class T>
T* manage(T* widget) { return widget; }
struct Menu : Widget {
  std::vector<std::unique_ptr<MenuItem>> items;
  std::shared_ptr<StyleContext> style = std::make_shared<StyleContext>();
  std::shared_ptr<StyleContext> get_style_context() { return style; }
  void append(MenuItem& item) { items.emplace_back(&item); }
  void show_all() {}
  void attach_to_widget(Widget&) { std::printf("attached\n"); }
  void popup_at_pointer(GdkEvent* event) {
    std::printf("popup at %d:", reinterpret_cast<GdkEventButton*>(event)->button);
    for (auto& item : items) std::printf(" [%s]", item->label.c_str());
    std::printf("\n");
  }
};
}  // namespace Gtk

struct Task {
  Json::Value config_;
  bool minimized_ = false;
  Gtk::Widget button;
  std::unique_ptr<Gtk::Menu> menu_;
  bool minimized() const { return minimized_; }
  void set_minimize_hint() { std::printf("hint\n"); }
  void minimize(bool set) { std::printf("minimize %d\n", set); }
  void close() { std::printf("close\n"); }
  void show_menu(GdkEventButton*);
};

@SHOW_MENU@

int main(int argc, char** argv) {
  Task task;
  GdkEventButton bt{3};
  std::string scenario = argv[1];
  if (scenario == "labels") {
    Json::Reader().parse(argv[2], task.config_);
  } else if (scenario == "minimized") {
    task.minimized_ = true;
  }
  task.show_menu(&bt);
  for (auto& item : task.menu_->items) {
    std::printf("activate %s\n", item->label.c_str());
    item->activate.handler();
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    out = tmp_path_factory.mktemp("waybar") / "menu"
    src = out.with_suffix(".cpp")
    src.write_text(HARNESS.replace("@SHOW_MENU@", show_menu()))
    return compile_c(out, [src], cc="c++", flags=["-std=c++20"], pkgs=["jsoncpp"],
                     counted=False)


def run(harness, *args):
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_the_menu_of_a_window_on_the_desktop(harness):
    assert run(harness, "plain") == [
        "class taskbar-menu", "attached", "popup at 3: [Minimize] [Close]",
        # Minimizing aims at the button, as the click action "minimize" does
        "activate Minimize", "hint", "minimize 1",
        "activate Close", "close"]


def test_a_minimized_window_can_only_be_closed(harness):
    assert run(harness, "minimized")[2:] == ["popup at 3: [Close]", "activate Close", "close"]


def test_the_labels_come_from_the_config(harness):
    config = json.dumps({"menu-minimize": "Minimieren", "menu-close": "Schließen"})
    assert run(harness, "labels", config)[2] == "popup at 3: [Minimieren] [Schließen]"


def test_menu_is_a_built_in_action():
    """Else waybar would also run "menu" as a shell command (AModule, issue #3284)."""
    assert 'v == "fullscreen" || v == "close" || v == "menu";' in \
        added("src/modules/wlr/taskbar.cpp")
    assert 'else if (action == "menu")\n    show_menu(bt);' in added("src/modules/wlr/taskbar.cpp")
    assert "*menu*:" in added("man/waybar-wlr-taskbar.5.scd")


def test_the_package_applies_the_patch_and_takes_waybar_s_place():
    pkgbuild = (WAYBAR / "PKGBUILD").read_text()
    assert f'patch -Np1 -i "$srcdir/{PATCH.name}"' in pkgbuild
    assert "replaces=(waybar)" in pkgbuild and "conflicts=(waybar)" in pkgbuild
    assert 'provides=("waybar=$pkgver")' in pkgbuild
    # The desktop's bar gets it: the image and every update bring it along
    desktop = (DESK / "PKGBUILD").read_text()
    depends = re.search(r"^depends=\((.*?)\)", desktop, re.M | re.S).group(1).split()
    assert "pocketarch-waybar" in depends and "waybar" not in depends


def test_the_bar_asks_for_the_menu():
    text = (DESK / "waybar.jsonc").read_text()
    taskbar = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))["wlr/taskbar"]
    assert taskbar["on-click-right"] == "menu"
    assert (taskbar["menu-minimize"], taskbar["menu-close"]) == ("@MINIMIZE@", "@CLOSE@")
