const firstMaps = new WeakMap();
let anchoredPull = null;

function closeOtherMaps(pull, map) {
    for (const other of pull.querySelectorAll(".pull-body > .mechanic-diagram[open]")) {
        if (other !== map) other.open = false;
    }
}

function showFirstIssue(pull) {
    const map = firstMaps.get(pull);
    closeOtherMaps(pull, map);
    if (!map) return;
    map.open = true;
    map.querySelector(".map-time[checked]").checked = true;
}

let openingLinkedPull = null;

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
    closeOtherMaps(pull, control.closest(".mechanic-diagram"));
    selectMapControl(control);
    const frame = document.getElementById(control.getAttribute("aria-controls"));
    frame.focus({preventScroll: true});
    // Let even the final card reach the top of the viewport.
    const top = Math.ceil(window.scrollY + pull.getBoundingClientRect().top);
    document.body.style.minHeight = `calc(${top}px + 100dvh)`;
    anchoredPull = pull;
    pull.scrollIntoView({block: "start"});
});

function showLinkedFrame() {
    const control = document.getElementById(location.hash.slice(1));
    if (!control?.matches("input.map-time")) return;
    const map = control.closest(".mechanic-diagram");
    const pull = map.closest(".pull");
    if (!pull.open) openingLinkedPull = pull;
    closeOtherMaps(pull, map);
    selectMapControl(control);
    map.querySelector(".map-view-switch input").checked = true;
}

window.addEventListener("hashchange", showLinkedFrame);

const pulls = document.querySelectorAll("details.pull");
for (const pull of pulls) {
    firstMaps.set(pull, pull.querySelector(".pull-body > .mechanic-diagram[open]"));
    pull.addEventListener("toggle", () => {
        if (!pull.open && anchoredPull === pull) {
            anchoredPull = null;
            document.body.style.removeProperty("min-height");
        }
        if (openingLinkedPull === pull) openingLinkedPull = null;
        else if (pull.open) showFirstIssue(pull);
    });
}

window.addEventListener("pageshow", () => {
    if (location.hash) {
        showLinkedFrame();
        return;
    }
    for (const pull of pulls) {
        pull.open = false;
        showFirstIssue(pull);
    }
});
