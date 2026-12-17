import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./app.css";

import { mount } from "svelte";
import App from "./App.svelte";
import { applyAppearance } from "./lib/appearance.svelte";
import { lang } from "./lib/i18n";

applyAppearance(); // before the first paint: no flash of the wrong theme
document.documentElement.lang = lang; // spelling and screen readers follow the chosen language

mount(App, { target: document.getElementById("app")! });
