"""Exercise the shared NGL viewer's real hidden-to-visible lifecycle."""

import json
import time

import numpy as np
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as ec
from selenium.webdriver.support.wait import WebDriverWait

VIEW_STATE = """
const view = window.structureViewportTestView;
const viewer = view?.stage?.viewer;
const canvas = viewer?.renderer?.domElement;
function bounds(el) {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {width: r.width, height: r.height};
}
return {
    webgl: window.structureViewportWebGL,
    view_id: view?.cid,
    connected: Boolean(view?.el.isConnected),
    hook: Boolean(view?._aiidalabViewport),
    outer: bounds(view?.el),
    inner: bounds(viewer?.container),
    canvas: canvas ? [canvas.width, canvas.height] : null,
    canvas_bounds: bounds(canvas),
    atoms: view?.stage.compList.reduce(
        (n, c) => n + (c.structure?.atomCount || 0), 0) || 0,
    camera: Array.from(view?.stage.viewerControls?.getOrientation().elements || []),
    fallback: document.querySelector('.structure-viewer')?.textContent.includes(
        'does not seem to support') || false
};
"""


def test_hidden_structure_viewer_recovers_and_preserves_selection(
    selenium_driver, final_screenshot, screenshot_dir, request
):
    driver = selenium_driver("tests_notebooks/structure_viewport.ipynb")
    # Explicit waits below own their timeout; missing elements must not add 60s.
    driver.implicitly_wait(0)
    wait = WebDriverWait(driver, 30)
    phase = "WebGL capability"
    checkpoints: list[dict] = []

    def state():
        return driver.execute_script(VIEW_STATE)

    def save_state():
        checkpoints.append({"phase": phase, "state": state()})
        (screenshot_dir / "structure_viewport_state.json").write_text(
            json.dumps(checkpoints, indent=2)
        )

    request.addfinalizer(save_state)

    def until(name, condition):
        nonlocal phase
        phase = name
        result = wait.until(condition, message=name)
        checkpoints.append({"phase": name, "state": state()})
        return result

    capability = driver.execute_script(
        """
        const c = document.createElement('canvas');
        const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
        const result = {available: Boolean(gl)};
        if (gl) {
            result.renderer = gl.getParameter(gl.RENDERER);
            result.version = gl.getParameter(gl.VERSION);
            gl.getExtension('WEBGL_lose_context')?.loseContext();
        }
        window.structureViewportWebGL = result;
        return result;
        """
    )
    assert capability["available"], (
        "WebGL unavailable: configure a software renderer before testing NGL; "
        "see structure_viewport_state.json"
    )

    def ready(_):
        s = state()
        return s["connected"] and s["canvas"] is not None and s["atoms"] > 0

    def hidden(_):
        s = state()
        return s["outer"] is not None and s["outer"]["width"] == 0

    def visible(_):
        s = state()
        return (
            s["canvas"] is not None
            and min(s["canvas"]) > 0
            and s["canvas_bounds"]["width"] > 0
            and s["canvas_bounds"]["height"] > 0
        )

    def camera():
        return state()["camera"]

    def stage_zero_viewport():
        # Reproduce the reported zero viewport deterministically, rather than
        # assuming every NGL/browser version initializes hidden canvases at 0x0.
        driver.execute_script("window.structureViewportTestView.setSize('0px', '0px')")
        until(
            "zero viewport staged while hidden", lambda _: state()["canvas"] == [0, 0]
        )

    until("NGL renderer and molecule ready", ready)
    until("initial panel hidden", hidden)
    stage_zero_viewport()
    toggle = driver.find_element(By.XPATH, '//button[text()="Show structure"]')
    toggle.click()
    until("first hidden-to-visible recovery", visible)
    until("camera ready", lambda _: len(camera()) == 16)
    driver.find_element(
        By.XPATH, "//label[text()='Select atoms:']/following-sibling::input"
    ).send_keys("1 2")
    driver.find_element(By.XPATH, '//button[text()="Apply selection"]').click()
    until(
        "atom selection applied",
        lambda _: (
            "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text
        ),
    )
    original_camera = camera()
    canvas = driver.find_element(By.CSS_SELECTOR, ".structure-viewer canvas")
    ActionChains(driver).click_and_hold(canvas).move_by_offset(
        35, 20
    ).release().perform()
    until("camera rotation observed", lambda _: camera() != original_camera)
    camera_value = camera()
    camera_changed_at = time.monotonic()

    def camera_stopped(_):
        nonlocal camera_value, camera_changed_at
        value = camera()
        if value != camera_value:
            camera_value = value
            camera_changed_at = time.monotonic()
        return time.monotonic() - camera_changed_at >= 0.5

    until("camera rotation settled", camera_stopped)
    chosen_camera = camera_value

    toggle.click()
    until("panel hidden after rotation", hidden)
    toggle.click()
    until("panel reopened after rotation", visible)
    np.testing.assert_allclose(camera(), chosen_camera, rtol=0, atol=1e-10)
    assert "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text

    # Reconstruct the frontend view of the same model while its parent is hidden.
    toggle.click()
    until("panel hidden before remount", hidden)
    old_view_id = state()["view_id"]
    detach = driver.find_element(By.XPATH, '//button[text()="Detach viewer"]')
    old_canvas = driver.find_element(By.CSS_SELECTOR, ".structure-viewer canvas")
    detach.click()
    until("old frontend removed", ec.staleness_of(old_canvas))
    detach.click()
    until(
        "new frontend ready", lambda d: ready(d) and state()["view_id"] != old_view_id
    )
    until("remounted panel hidden", hidden)
    stage_zero_viewport()
    toggle.click()
    until("remounted viewport recovered", visible)
    assert "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text

    camera_before_resize = camera()
    driver.set_window_size(1100, 800)

    def resized(_):
        s = state()
        return visible(_) and all(
            abs(s["canvas_bounds"][axis] - s["outer"][axis]) < 2
            for axis in ("width", "height")
        )

    until("viewport matches resized host", resized)
    np.testing.assert_allclose(camera(), camera_before_resize, rtol=0, atol=1e-10)
    phase = "complete"
