import { mount } from 'svelte'
import './app.css'
import App from './App.svelte'

const target = document.getElementById('app')
const demo = import.meta.env.MODE === 'demo'
if (target) {
  if (demo && window.location.hash === '#dock') {
    // Живая демка док-панели: отдельный лёгкий экран без сайдбара и баннера.
    void import('./dock')
  } else {
    mount(App, { target })
  }
}
