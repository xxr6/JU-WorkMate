import { createApp } from "vue";
import App from "./App.vue";
import { createPinia } from "pinia";
import router from "./router";
import { modal } from "./directives/modal";
import "element-plus/es/components/message/style/css";
import "element-plus/es/components/message-box/style/css";
import { MotionPlugin } from "@vueuse/motion";
import "./style.css";
createApp(App)
  .use(MotionPlugin)
  .directive("modal", modal)
  .use(createPinia())
  .use(router)
  .mount("#app");
