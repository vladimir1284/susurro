import "./app.css";
import { mount } from "svelte";
import App from "./App.svelte";
import { followSystem } from "./lib/theme";

followSystem();
export default mount(App, { target: document.getElementById("app")! });
