function initAquaLayout() {

    const main = document.querySelector("main");

    if (!main || document.getElementById("aq-navigation")) {
        return;
    }

    const paths = {
        overview:
            '<rect x="3" y="3" width="7" height="7" rx="1"/>' +
            '<rect x="14" y="3" width="7" height="7" rx="1"/>' +
            '<rect x="3" y="14" width="7" height="7" rx="1"/>' +
            '<rect x="14" y="14" width="7" height="7" rx="1"/>',

        analytics:
            '<path d="M3 3v18h18M7 14l4-4 4 3 6-7"/>',

        controls:
            '<path d="M4 6h16M4 12h16M4 18h16"/>' +
            '<circle cx="8" cy="6" r="2" fill="white"/>' +
            '<circle cx="15" cy="12" r="2" fill="white"/>' +
            '<circle cx="10" cy="18" r="2" fill="white"/>',

        history:
            '<path d="M3 12a9 9 0 1 0 3-7M3 4v7h7"/>' +
            '<path d="M12 7v5l3 2"/>',

        tank:
            '<ellipse cx="12" cy="5" rx="8" ry="3"/>' +
            '<path d="M4 5v14c0 4 16 4 16 0V5"/>',

        soil:
            '<path d="M12 22v-9M12 13C5 13 3 9 3 5c6 0 9 3 9 8Z"/>' +
            '<path d="M12 12c0-6 4-9 9-9 0 6-3 9-9 9Z"/>',

        rain:
            '<path d="M6 14a5 5 0 1 1 1-10 6 6 0 0 1 11 3 4 4 0 0 1 0 8"/>' +
            '<path d="m8 17-2 3m7-3-2 3m7-3-2 3"/>',

        lid:
            '<rect x="4" y="9" width="16" height="12" rx="2"/>' +
            '<path d="M4 6h16M9 3h6"/>',

        pump:
            '<circle cx="12" cy="12" r="8"/>' +
            '<path d="m9 8 7 4-7 4ZM2 12h2m16 0h2"/>',

        insights:
            '<path d="M9 18h6m-6 3h6"/>' +
            '<path d="M8 15a7 7 0 1 1 8 0l-1 2H9Z"/>',

        alert:
            '<path d="M12 3 2 20h20L12 3Zm0 6v5m0 3v1"/>',

        device:
            '<rect x="5" y="3" width="14" height="18" rx="3"/>' +
            '<path d="M9 17h6"/>'
    };

    function icon(name) {

        const span = document.createElement("span");

        span.className = "aq-icon";
        span.setAttribute("aria-hidden", "true");

        span.innerHTML =
            '<svg viewBox="0 0 24 24">' +
            (paths[name] || paths.overview) +
            '</svg>';

        return span;
    }

    function byTitle(title) {

        return Array.from(main.querySelectorAll("h2"))
            .find(h => h.textContent.trim() === title);
    }

    function topLevel(node) {

        if (!node) return null;

        while (node && node.parentElement !== main) {
            node = node.parentElement;
        }

        return node;
    }

    const monitoring = byTitle("Water and soil monitoring");
    const systemStatus = byTitle("System status");

    if (!monitoring || !systemStatus) {
        console.warn("AquaReserve layout: headings missing.");
        return;
    }

    const monitoringGrid = monitoring.nextElementSibling;
    const statusGrid = systemStatus.nextElementSibling;

    const intelligence = document.getElementById("intelligencePanel");
    const anomalyList = document.getElementById("anomalyList");
    const anomalyPanel = anomalyList?.parentElement;

    const groups = {
        overview: [
            topLevel(monitoring),
            topLevel(monitoringGrid),
            intelligence,
            topLevel(systemStatus),
            topLevel(statusGrid),
            topLevel(document.getElementById("alert-list")),
            topLevel(document.getElementById("updated"))
        ],

        analytics: [
            topLevel(byTitle("Historical analytics")),
            topLevel(document.getElementById("water-chart")),
            topLevel(document.getElementById("soil-chart")),
            document.getElementById("predictionPanel"),
            document.getElementById("dailyAnalytics")
        ],

        controls: [
            document.getElementById("simulationControls")
        ],

        history: [
            document.getElementById("controlHistory")
        ]
    };

    // Validate the layout before moving any existing cards.
    const required = Object.values(groups).flat();

    if (
        required.some(node => !node || node.parentElement !== main)
        || new Set(required).size !== required.length
    ) {
        console.warn(
            "AquaReserve layout: existing card structure differs."
        );
        return;
    }

    if (anomalyPanel && intelligence.contains(anomalyPanel)
        && anomalyPanel !== intelligence) {

        anomalyPanel.classList.add("card", "chart-card");
        anomalyPanel.style.borderTop = "";
        anomalyPanel.style.padding = "24px";

        groups.analytics.push(anomalyPanel);
    }

    const pages = {
        overview: "Overview",
        analytics: "Analytics",
        controls: "System controls",
        history: "History"
    };

    const navigation = document.createElement("nav");

    navigation.id = "aq-navigation";
    navigation.className = "aq-navigation";
    navigation.setAttribute("aria-label", "Dashboard navigation");

    const buttons = {};
    const panels = {};

    main.prepend(navigation);

    for (const [key, title] of Object.entries(pages)) {

        const button = document.createElement("button");

        button.type = "button";
        button.className = "aq-nav-button";

        button.append(icon(key), document.createTextNode(title));

        navigation.appendChild(button);
        buttons[key] = button;

        const panel = document.createElement("section");

        panel.id = "aq-panel-" + key;
        panel.className = "aq-tab-panel";
        panel.hidden = key !== "overview";

        const heading = document.createElement("h1");

        heading.className = "aq-page-title";
        heading.textContent = title;

        panel.appendChild(heading);

        for (const node of groups[key]) {
            panel.appendChild(node);
        }

        main.appendChild(panel);
        panels[key] = panel;

        button.addEventListener("click", () => {

            history.replaceState(
                null, "", "#" + key
            );

            showPage(key);
        });
    }

    function showPage(selected) {

        if (!panels[selected]) {
            selected = "overview";
        }

        for (const key of Object.keys(panels)) {

            const active = key === selected;

            panels[key].hidden = !active;

            buttons[key].classList.toggle(
                "active", active
            );

            buttons[key].setAttribute(
                "aria-pressed", String(active)
            );
        }

        if (typeof chartHover !== "undefined") {

            for (const id of Object.keys(chartHover)) {

                delete chartHover[id];

                if (typeof hideChartTooltip === "function") {
                    hideChartTooltip(id);
                }
            }
        }

        if (selected === "analytics") {

            requestAnimationFrame(() => {

                if (typeof drawCharts === "function") {
                    drawCharts();
                }
            });
        }
    }

    const metricIcons = {
        "supply-value": "tank",
        "roof-value": "tank",
        "soil-value": "soil",
        "rain": "rain",
        "lid": "lid",
        "pump1": "pump",
        "pump2": "pump",
        "mode": "controls"
    };

    for (const [id, name] of Object.entries(metricIcons)) {

        const value = document.getElementById(id);
        const label = value?.previousElementSibling;

        if (label) {

            label.classList.add("aq-metric-label");
            label.prepend(icon(name));
        }
    }

    for (const id of ["supply-water", "roof-water"]) {

        const water = document.getElementById(id);

        if (water?.parentElement) {
            water.parentElement.classList.add("aq-tank");
        }
    }

    const headingIcons = {
        "Intelligent insights": "insights",
        "System alerts": "alert",
        "Device information": "device",
        "Predictive water analytics": "analytics",
        "Daily water management": "analytics",
        "Sensor anomaly detection": "alert",
        "Control history": "history"
    };

    main.querySelectorAll("h2").forEach(heading => {

        const name = headingIcons[heading.textContent.trim()];

        if (name) {

            const element = icon(name);

            element.classList.add("aq-heading-icon");

            heading.prepend(element);
        }
    });

    const initialPage = location.hash.slice(1);

    showPage(panels[initialPage] ? initialPage : "overview");
}

document.addEventListener(
    "DOMContentLoaded",
    initAquaLayout
);

document.addEventListener("DOMContentLoaded", function() {

    const header = document.querySelector("header");

    const connection = document.getElementById("connection");

    const logout = document.querySelector(
        'form[action="/logout"]'
    );

    if (!header || !connection || !logout) {
        return;
    }

    const auth = logout.parentElement;

    if (header.contains(auth)) return;

    const group = document.createElement("div");

    group.className = "aq-header-actions";

    auth.classList.add("aq-auth-actions");

    group.append(connection, auth);

    header.appendChild(group);
});
