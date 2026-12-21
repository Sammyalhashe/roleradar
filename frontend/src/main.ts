import { mount } from 'svelte'
import './app.css'
import App from './App.svelte'
import { initNative } from './lib/native'

if ('serviceWorker' in navigator) {
  navigator.serviceWorker
    .register('/sw.js')
    .catch((error: unknown) => console.warn('service worker registration failed', error))
}

initNative().catch((error: unknown) => console.warn('native init failed', error))

mount(App, { target: document.getElementById('app')! })
