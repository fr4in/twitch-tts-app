import { mount } from 'svelte'
import './app.css'
import Dock from './pages/Dock.svelte'

const target = document.getElementById('app')
if (target) {
  mount(Dock, { target })
}
