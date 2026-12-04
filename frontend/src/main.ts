import { mount } from "svelte";
import "./app.css";
import Root from "./Root.svelte";
import { appUpdate } from "./lib/stores/appUpdate.svelte";
import { reloadOnStaleBuild } from "./lib/utils/staleBuild";

reloadOnStaleBuild(window, import.meta.url);
appUpdate.register();

const target = document.querySelector("#app");
if (!target) throw new Error("index.html has no #app element to mount Overture in");
const app = mount(Root, { target });

export default app;
