import { createApp } from "vue";
import App from "./App.vue";
import { createPinia } from "pinia";
import router from "./router";
import { modal } from "./directives/modal";
import "./style.css";
createApp(App)
  .directive("modal", modal)
  .use(createPinia())
  .use(router)
  .mount("#app");
