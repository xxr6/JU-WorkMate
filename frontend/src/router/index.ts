import { createRouter, createWebHashHistory } from "vue-router";
import { useSession } from "../stores/session";
const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {
      path: "/login",
      component: () => import("../views/LoginView.vue"),
      meta: { title: "登录工作空间", public: true },
    },
    {
      path: "/",
      component: () => import("../views/HomeView.vue"),
      meta: { title: "工作台" },
    },
    {
      path: "/documents",
      component: () => import("../views/DocumentsView.vue"),
      meta: { title: "知识文档" },
    },
    {
      path: "/knowledge",
      component: () => import("../views/KnowledgeView.vue"),
      meta: { title: "我的知识库" },
    },
    {
      path: "/archives",
      component: () => import("../views/ArchivesView.vue"),
      meta: { title: "归档文档" },
    },
    {
      path: "/operations",
      component: () => import("../views/OperationsView.vue"),
      meta: { title: "系统运维", permission: "system.manage" },
    },
    {
      path: "/upload",
      component: () => import("../views/DocumentsView.vue"),
      meta: { title: "上传文档", permission: "document.upload" },
    },
    {
      path: "/reviews",
      component: () => import("../views/DocumentsView.vue"),
      meta: { title: "审核与发布", permission: "document.approve" },
    },
    {
      path: "/chat",
      component: () => import("../views/ChatView.vue"),
      meta: { title: "知识问答", permission: "document.read" },
    },
    {
      path: "/organization",
      component: () => import("../views/OrganizationView.vue"),
      meta: { title: "组织与人员", permission: "organization.read" },
    },
    {
      path: "/access",
      component: () => import("../views/AccessView.vue"),
      meta: { title: "角色与权限", permission: "role.manage" },
    },
    {
      path: "/libraries",
      component: () => import("../views/LibrariesView.vue"),
      meta: { title: "知识库与策略", permission: "kb.manage" },
    },
    {
      path: "/audit",
      component: () => import("../views/AuditView.vue"),
      meta: { title: "审计追踪", permission: "audit.read" },
    },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});
router.beforeEach(async (to) => {
  const session = useSession();
  await session.boot();
  if (!to.meta.public && !session.me) return "/login";
  if (to.path === "/login" && session.me) return "/";
  if (to.meta.permission && !session.can(String(to.meta.permission)))
    return "/";
});
router.afterEach((to) => {
  document.title = `${String(to.meta.title)} · JWM`;
});
export default router;
