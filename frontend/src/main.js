import { createApp } from 'vue'
import ChatBox from './ChatBox.vue'
// Fuentes empaquetadas en el build: el NAS no depende de ningún CDN.
import '@fontsource-variable/literata'
import '@fontsource/atkinson-hyperlegible/400.css'
import '@fontsource/atkinson-hyperlegible/700.css'
import './styles.css'

createApp(ChatBox).mount('#app')
