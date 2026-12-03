import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./app.css";

import { mount } from "svelte";
import App from "./App.svelte";
import { applyAppearance } from "./lib/appearance.svelte";

applyAppearance(); // before the first paint: no flash of the wrong theme

mount(App, { target: document.getElementById("app")! });
