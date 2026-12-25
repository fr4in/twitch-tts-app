import { mount } from 'svelte'
import './app.css'
import DockDemo from './pages/DockDemo.svelte'

const target = document.getElementById('app')
if (target) {
  document.title = 'Twitch TTS — демо OBS'
  mount(DockDemo, { target })
}
