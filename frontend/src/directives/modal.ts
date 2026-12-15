import type { Directive } from "vue";
// Native modal dialogs provide keyboard focus containment and return focus to the opener.
export const modal: Directive<HTMLDialogElement, () => void> = {
  mounted(element, binding) {
    element.removeAttribute("open");
    element.showModal();
    element.addEventListener("cancel", (event) => {
      event.preventDefault();
      binding.value();
    });
  },
  beforeUnmount(element) {
    if (element.open) element.close();
  },
};
