(function () {
    "use strict";

    function initPasswordToggles() {
        var toggleButtons = document.querySelectorAll("[data-password-toggle]");
        toggleButtons.forEach(function (button) {
            button.addEventListener("click", function () {
                var targetId = button.getAttribute("data-target");
                var input = targetId
                    ? document.getElementById(targetId)
                    : button.closest(".password-input-wrap")?.querySelector("input");

                if (!input) {
                    return;
                }

                var shouldShow = input.type === "password";
                var fieldLabel = button.getAttribute("data-label") || "password";
                var nextActionText = (shouldShow ? "Hide " : "Show ") + fieldLabel;

                input.type = shouldShow ? "text" : "password";
                button.setAttribute("data-visible", shouldShow ? "true" : "false");
                button.setAttribute("aria-pressed", shouldShow ? "true" : "false");
                button.setAttribute("aria-label", nextActionText);
                button.setAttribute("title", nextActionText);
            });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initPasswordToggles);
    } else {
        initPasswordToggles();
    }
})();
