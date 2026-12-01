const firstMaps = new WeakMap();
let anchoredPull = null;

function featureMap(pull, map) {
    const current = pull.querySelector(".pull-body > .mechanic-diagram");
    if (current === map) return;
    current.open = false;
    current.before(map);
}

function showFirstIssue(pull) {
    const map = firstMaps.get(pull);
    if (map) {
        featureMap(pull, map);
        map.open = true;
        map.querySelector(".map-time[checked]").checked = true;
    }
}

const geometryLink = document.querySelector(".geometry-notice a");
const geometryControl = geometryLink && document.getElementById(geometryLink.hash.slice(1));
let openingGeometryPull = null;

function selectMapControl(control) {
    for (let section = control.closest("details"); section; section = section.parentElement.closest("details")) {
        section.open = true;
    }
    control.checked = true;
}

document.addEventListener("click", event => {
    const jump = event.target.closest(".brief-map-jump");
    if (!jump) return;
    const control = document.getElementById(jump.dataset.timeControl);
    if (!control) return;
    const pull = jump.closest(".pull");
    featureMap(pull, control.closest(".mechanic-diagram"));
    selectMapControl(control);
    const frame = document.getElementById(control.getAttribute("aria-controls"));
    frame.focus({preventScroll: true});
    // Let even the final card reach the top of the viewport.
    const top = Math.ceil(window.scrollY + pull.getBoundingClientRect().top);
    document.body.style.minHeight = `calc(${top}px + 100dvh)`;
    anchoredPull = pull;
    pull.scrollIntoView({block: "start"});
});

function showGeometryFrame() {
    if (!geometryControl) return;
    const map = geometryControl.closest(".mechanic-diagram");
    const pull = map.closest(".pull");
    if (!pull.open) openingGeometryPull = pull;
    featureMap(pull, map);
    selectMapControl(geometryControl);
    map.querySelector(".map-view-switch input").checked = true;
}

if (geometryLink) {
    geometryLink.addEventListener("click", showGeometryFrame);
    window.addEventListener("hashchange", () => {
        if (geometryLink.hash === location.hash) showGeometryFrame();
    });
}

const pulls = document.querySelectorAll("details.pull");
for (const pull of pulls) {
    firstMaps.set(pull, pull.querySelector(".pull-body > .mechanic-diagram"));
    pull.addEventListener("toggle", () => {
        if (!pull.open && anchoredPull === pull) {
            anchoredPull = null;
            document.body.style.removeProperty("min-height");
        }
        if (openingGeometryPull === pull) openingGeometryPull = null;
        else if (pull.open) showFirstIssue(pull);
    });
}

window.addEventListener("pageshow", () => {
    // Honour a link directly to a cast with conflicting position samples.
    if (location.hash) {
        if (geometryLink?.hash === location.hash) showGeometryFrame();
        return;
    }
    for (const pull of pulls) {
        pull.open = false;
        showFirstIssue(pull);
    }
});
