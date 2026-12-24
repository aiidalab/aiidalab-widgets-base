"""Exercise the shared NGL viewer's real hidden-to-visible lifecycle."""

import json
import time

import numpy as np
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as ec
from selenium.webdriver.support.wait import WebDriverWait


def test_hidden_structure_viewer_recovers_and_preserves_selection(
    selenium_driver, final_screenshot
):
    driver = selenium_driver("tests_notebooks/structure_viewport.ipynb")
    wait = WebDriverWait(driver, 30)

    def canvas_size():
        return driver.execute_script(
            "const c=document.querySelector('.structure-viewer canvas');"
            "return c ? [c.width,c.height] : null;"
        )

    # Ensure NGL really initialized while the containing panel was hidden.
    wait.until(lambda _: canvas_size() == [0, 0])
    toggle = driver.find_element(By.XPATH, '//button[text()="Show structure"]')
    toggle.click()
    wait.until(lambda _: all(canvas_size() or [0, 0]))
    wait.until(
        lambda _: (
            driver.find_element(By.CLASS_NAME, "viewport-camera-state").text != "[]"
        )
    )
    driver.find_element(
        By.XPATH, "//label[text()='Select atoms:']/following-sibling::input"
    ).send_keys("1 2")
    driver.find_element(By.XPATH, '//button[text()="Apply selection"]').click()
    wait.until(
        lambda _: (
            "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text
        )
    )
    original_camera = driver.find_element(By.CLASS_NAME, "viewport-camera-state").text
    canvas = driver.find_element(By.CSS_SELECTOR, ".structure-viewer canvas")
    ActionChains(driver).click_and_hold(canvas).move_by_offset(
        35, 20
    ).release().perform()
    wait.until(
        lambda _: (
            driver.find_element(By.CLASS_NAME, "viewport-camera-state").text
            != original_camera
        )
    )
    camera_value = ""
    camera_changed_at = time.monotonic()

    def camera_stopped(_):
        nonlocal camera_value, camera_changed_at
        value = driver.find_element(By.CLASS_NAME, "viewport-camera-state").text
        if value != camera_value:
            camera_value = value
            camera_changed_at = time.monotonic()
        return time.monotonic() - camera_changed_at >= 0.5

    # NGL's mouse rotation can continue briefly after the button is released.
    wait.until(camera_stopped)
    camera = json.loads(camera_value)

    toggle.click()
    toggle.click()
    wait.until(lambda _: all(canvas_size() or [0, 0]))
    np.testing.assert_allclose(
        json.loads(driver.find_element(By.CLASS_NAME, "viewport-camera-state").text),
        camera,
        rtol=0,
        atol=1e-10,
    )
    assert "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text

    # Reconstruct the frontend view of the same model while its parent is hidden.
    toggle.click()
    detach = driver.find_element(By.XPATH, '//button[text()="Detach viewer"]')
    old_canvas = driver.find_element(By.CSS_SELECTOR, ".structure-viewer canvas")
    detach.click()
    wait.until(ec.staleness_of(old_canvas))
    detach.click()
    wait.until(lambda _: canvas_size() == [0, 0])
    toggle.click()
    wait.until(lambda _: all(canvas_size() or [0, 0]))
    assert "Distance:" in driver.find_element(By.CLASS_NAME, "structure-viewer").text

    driver.set_window_size(1100, 800)
    wait.until(
        lambda _: driver.execute_script(
            "const w=document.querySelector('.structure-viewer .view-box > div');"
            "const c=w.querySelector('canvas');"
            "return Math.abs(c.getBoundingClientRect().width-w.getBoundingClientRect().width)<2;"
        )
    )
