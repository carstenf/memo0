// memo0: the custom menu (Einstellungen, Dokumente) goes to the top of the sidebar, above Home, styled like Home.
(function () {
  var menu = document.getElementById("custom-menu"), side = document.querySelector(".sidebar-menu");
  if (!menu || !side) return;
  Array.from(menu.querySelectorAll("a")).reverse().forEach(function (a) {
    var icon = a.querySelector("i"), span = document.createElement("span");
    a.className = "sidebar-link sidebar-link-with-icon";
    span.className = "sidebar-icon";
    if (icon) span.appendChild(icon);
    a.prepend(span);
    side.prepend(a);
  });
  menu.closest("details").remove();
})();
