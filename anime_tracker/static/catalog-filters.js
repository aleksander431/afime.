const inactiveFilters = document.querySelector("[data-collapse-on-mobile]");
if (inactiveFilters && window.matchMedia("(max-width: 49rem)").matches) {
  inactiveFilters.open = false;
}
