// Executed in the existing NGLView; never construct a second view of its model.
(function () {
    const view = this;
    if (view._aiidalabViewport) {
        view._aiidalabViewport.schedule();
        return;
    }

    let frame = null;
    let closed = false;
    let needsFraming = false;

    function repair() {
        frame = null;
        if (closed || !view.el.isConnected) return;
        // NGL keeps its fallback message when WebGL context creation fails.
        const canvas = view.stage.viewer?.renderer?.domElement;
        if (!canvas) return;
        needsFraming ||= canvas.width === 0 || canvas.height === 0;
        const bounds = view.el.getBoundingClientRect();
        const sidebar = view.stage_widget?.sidebar?.dom;
        const width = bounds.width - (sidebar?.getBoundingClientRect().width || 0);
        // A hidden panel must not overwrite a working viewport with zeroes.
        if (width <= 0 || bounds.height <= 0) return;

        const inner = view.stage.viewer.container.getBoundingClientRect();
        if (canvas.width === 0 || canvas.height === 0 ||
            Math.abs(inner.width - width) > 1 ||
            Math.abs(inner.height - bounds.height) > 1) {
            view.handleResize();
        }
        if (needsFraming) {
            const molecule = view.stage.compList.find(component =>
                component.structure?.atomCount > 0);
            // Loading a component is asynchronous; its signal schedules a retry.
            if (!molecule) return;
            const orientation = view.model.get('_camera_orientation')?.slice();
            molecule.autoView('*', 0);
            // A reconstructed view can already have a user-selected camera.
            if (orientation?.length === 16 && orientation.every(Number.isFinite)) {
                view.set_camera_orientation(orientation);
            }
            needsFraming = false;
        }
        view.stage.viewer.requestRender();
    }

    function schedule() {
        if (!closed && frame === null) frame = requestAnimationFrame(repair);
    }

    const observer = new ResizeObserver(schedule);
    observer.observe(view.el);
    view.stage.signals.componentAdded.add(schedule);
    window.addEventListener('resize', schedule);
    document.addEventListener('visibilitychange', schedule);

    const remove = view.remove;
    function dispose() {
        if (closed) return;
        closed = true;
        if (frame !== null) cancelAnimationFrame(frame);
        observer.disconnect();
        view.stage.signals.componentAdded.remove(schedule);
        window.removeEventListener('resize', schedule);
        document.removeEventListener('visibilitychange', schedule);
        view.model.off('destroy', dispose, view);
        view.remove = remove;
        delete view._aiidalabViewport;
    }
    view.remove = function (...args) {
        dispose();
        return remove.apply(this, args);
    };
    view.model.on('destroy', dispose, view);
    view._aiidalabViewport = {schedule, dispose};
    schedule();
}).call(this);
