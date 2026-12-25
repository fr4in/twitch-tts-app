import { mount } from 'svelte'
import './app.css'
import App from './App.svelte'

const target = document.getElementById('app')
const demo = import.meta.env.MODE === 'demo'
if (target) {
  if (demo && window.location.hash === '#dock') {
    // Живая демка док-панели: интерактивное окно OBS с перетаскиваемым доком.
    void import('./obsDemo')
  } else {
    mount(App, { target })
  }
}
