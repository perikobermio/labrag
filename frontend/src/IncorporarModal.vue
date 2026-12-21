<script setup>
/**
 * Incorporar documentos: elegir uno o varios ficheros del equipo, la carpeta
 * de destino dentro de la de documentos y el nombre. La fecha del documento
 * no se pide: el servidor la saca del propio documento.
 * Varios ficheros se unen, en el orden de la lista, en uno solo.
 */
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps({
  abierto: Boolean,
  carpetas: { type: Array, default: () => [] }, // rutas relativas, ya ordenadas
  raiz: { type: String, default: '' },
  limiteMb: { type: Number, default: 100 },
})
const emit = defineEmits(['cerrar', 'incorporado'])

const dialogo = ref(null)
const selector = ref(null)
const partes = ref([]) // File[] en el orden en que se unirán
const carpeta = ref('')
const nombre = ref('')
const nombreTocado = ref(false)
const arrastrando = ref(false)
const fase = ref(null) // null | 'subiendo' | 'procesando'
const progreso = ref(0)
const error = ref(null)
let peticion = null

const FAMILIA = { pdf: 'pdf', docx: 'docx', txt: 'texto', md: 'texto' }
const EXTENSION = { pdf: '.pdf', docx: '.docx', texto: '.md' }
const NOMBRE_FAMILIA = { pdf: 'PDF', docx: 'DOCX', texto: 'Markdown' }

const extension = (f) => (f.name.includes('.') ? f.name.split('.').pop().toLowerCase() : '')
const sinExtension = (n) => n.replace(/\.[^.]+$/, '')

watch(
  () => props.abierto,
  async (abierto) => {
    if (abierto) {
      reiniciar()
      await nextTick()
      dialogo.value?.showModal()
    } else {
      dialogo.value?.close()
    }
  },
)

function reiniciar() {
  partes.value = []
  carpeta.value = ''
  nombre.value = ''
  nombreTocado.value = false
  error.value = null
  fase.value = null
  progreso.value = 0
}

function cerrar() {
  if (fase.value) return // no se cierra a mitad de una incorporación
  emit('cerrar')
}

function anadir(lista) {
  error.value = null
  const nuevos = Array.from(lista || [])
  // Sin duplicados por nombre+tamaño: elegir dos veces el mismo es un despiste.
  const clave = (f) => `${f.name}:${f.size}`
  const ya = new Set(partes.value.map(clave))
  partes.value = [...partes.value, ...nuevos.filter((f) => !ya.has(clave(f)))]
  if (selector.value) selector.value.value = ''
}

function soltar(evento) {
  arrastrando.value = false
  anadir(evento.dataTransfer.files)
}

function mover(i, delta) {
  const lista = [...partes.value]
  const [f] = lista.splice(i, 1)
  lista.splice(i + delta, 0, f)
  partes.value = lista
}
function quitar(i) {
  partes.value = partes.value.filter((_, k) => k !== i)
}

// El nombre se propone a partir del primer fichero mientras la persona no lo
// haya cambiado a mano.
watch(partes, (lista) => {
  const primero = lista[0]
  if (!nombreTocado.value) nombre.value = primero ? sinExtension(primero.name) : ''
})

const familias = computed(() => new Set(partes.value.map((f) => FAMILIA[extension(f)] || '?')))
const familia = computed(() => (familias.value.size === 1 ? [...familias.value][0] : null))
const noAdmitidos = computed(() => partes.value.filter((f) => !FAMILIA[extension(f)]))
const total = computed(() => partes.value.reduce((n, f) => n + f.size, 0))
const limite = computed(() => props.limiteMb * 1024 * 1024)
const nombreFinal = computed(() =>
  familia.value && familia.value !== '?' ? `${nombre.value.trim()}${EXTENSION[familia.value]}` : '',
)
const rutaFinal = computed(() =>
  [props.raiz, carpeta.value, nombreFinal.value].filter(Boolean).join('/'),
)

const problema = computed(() => {
  if (!partes.value.length) return 'Aukeratu fitxategi bat gutxienez.'
  if (noAdmitidos.value.length)
    return `Ez da onartzen: ${noAdmitidos.value.map((f) => f.name).join(', ')}.`
  if (!familia.value)
    return 'Ezin dira mota desberdinetako fitxategiak batu: batu PDFak bakarrik, DOCXak bakarrik edo TXT/MDak bakarrik.'
  if (total.value > limite.value)
    return `Guztira ${mb(total.value)} dira, eta gehienez ${props.limiteMb} MB onartzen dira.`
  if (!nombre.value.trim()) return 'Jarri izen bat dokumentuari.'
  return null
})

function mb(bytes) {
  if (bytes < 1024 ** 2) return `${Math.max(1, Math.round(bytes / 1024))} kB`
  return `${(bytes / 1024 ** 2).toFixed(1).replace('.', ',')} MB`
}

function incorporar() {
  if (problema.value || fase.value) return
  error.value = null
  const cuerpo = new FormData()
  partes.value.forEach((f) => cuerpo.append('files', f))
  cuerpo.append('folder', carpeta.value)
  cuerpo.append('name', nombre.value.trim())

  // XMLHttpRequest y no fetch: fetch no informa del progreso de subida, y con
  // 100 MB por una red lenta hace falta ver que algo avanza.
  const xhr = new XMLHttpRequest()
  peticion = xhr
  fase.value = 'subiendo'
  progreso.value = 0
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) progreso.value = e.loaded / e.total
  }
  xhr.upload.onload = () => (fase.value = 'procesando')
  xhr.onload = () => {
    peticion = null
    let datos = {}
    try {
      datos = JSON.parse(xhr.responseText)
    } catch {
      /* respuesta no JSON: se informa con el código */
    }
    fase.value = null
    if (xhr.status >= 400) {
      error.value = datos.detail || `Zerbitzariak ${xhr.status} itzuli du.`
      return
    }
    emit('incorporado', datos)
  }
  xhr.onerror = () => {
    peticion = null
    fase.value = null
    error.value = 'Ezin izan da zerbitzariarekin konektatu.'
  }
  xhr.open('POST', 'incorporate')
  xhr.send(cuerpo)
}
</script>

<template>
  <dialog ref="dialogo" class="modal" @cancel.prevent="cerrar" @click.self="cerrar">
    <form class="caja" method="dialog" @submit.prevent="incorporar">
      <header>
        <h2>Dokumentua gehitu</h2>
        <button type="button" class="cerrar" aria-label="Itxi" :disabled="!!fase" @click="cerrar">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
        </button>
      </header>

      <!-- 1. Ficheros -->
      <section class="paso">
        <h3><span class="num">1</span> Zure ordenagailuko fitxategiak</h3>
        <div
          class="soltar"
          :class="{ activa: arrastrando }"
          @dragover.prevent="arrastrando = true"
          @dragleave.prevent="arrastrando = false"
          @drop.prevent="soltar"
        >
          <input
            id="incorporar-ficheros"
            ref="selector"
            type="file"
            multiple
            accept=".pdf,.docx,.txt,.md"
            @change="anadir($event.target.files)"
          />
          <label for="incorporar-ficheros" class="boton-secundario">Fitxategiak aukeratu…</label>
          <span class="ayuda">edo arrastatu hona. PDF, DOCX, TXT edo MD.</span>
        </div>

        <ol v-if="partes.length" class="partes">
          <li v-for="(f, i) in partes" :key="`${f.name}:${f.size}`">
            <span class="orden">{{ i + 1 }}</span>
            <span class="tipo-fichero" :class="`ext-${extension(f)}`">{{ extension(f) || '?' }}</span>
            <span class="nombre">{{ f.name }}</span>
            <span class="tam">{{ mb(f.size) }}</span>
            <span class="mover" v-if="partes.length > 1">
              <button type="button" :disabled="i === 0" aria-label="Gora" @click="mover(i, -1)">↑</button>
              <button type="button" :disabled="i === partes.length - 1" aria-label="Behera" @click="mover(i, 1)">↓</button>
            </span>
            <button type="button" class="quitar" aria-label="Zerrendatik kendu" @click="quitar(i)">✕</button>
          </li>
        </ol>
        <p v-if="partes.length > 1 && familia && familia !== '?'" class="nota">
          {{ NOMBRE_FAMILIA[familia] }} bakar batean batuko dira, <strong>ordena honetan</strong>.
          <template v-if="familia === 'pdf'">Eskaneatutakoak OCRtik pasatzen dira lehenago.</template>
        </p>
        <div v-if="partes.length" class="cupo" :class="{ excedido: total > limite }">
          <span class="barra"><span :style="{ width: `${Math.min(100, (100 * total) / limite)}%` }"></span></span>
          {{ mb(total) }} de {{ limiteMb }} MB
        </div>
      </section>

      <!-- 2. Destino -->
      <section class="paso">
        <h3><span class="num">2</span> Helburuko karpeta</h3>
        <select v-model="carpeta" class="campo">
          <option value="">(karpeta nagusia)</option>
          <option v-for="c in carpetas" :key="c" :value="c">{{ c }}</option>
        </select>
      </section>

      <!-- 3. Nombre -->
      <section class="paso">
        <h3><span class="num">3</span> Izena</h3>
        <div class="con-sufijo">
          <input
            v-model="nombre"
            class="campo"
            type="text"
            placeholder="Ekainaren 17ko bileraren akta"
            @input="nombreTocado = true"
          />
          <span v-if="familia && familia !== '?'" class="sufijo">{{ EXTENSION[familia] }}</span>
        </div>
        <p class="nota">
          Dokumentuaren data dokumentutik bertatik ateratzen da: hasieran idatzita dagoena
          edo, halakorik ez badago, fitxategiaren izenekoa. Gero zuhaitzean zuzendu daiteke.
        </p>
      </section>

      <p v-if="rutaFinal && nombreFinal" class="destino" :title="rutaFinal">
        Hemen gordeko da: <code>{{ rutaFinal }}</code>
      </p>

      <p v-if="error" class="error" role="alert">{{ error }}</p>

      <footer>
        <span v-if="fase === 'subiendo'" class="estado">
          Igotzen… % {{ Math.round(progreso * 100) }}
        </span>
        <span v-else-if="fase === 'procesando'" class="estado">
          <span class="giro" aria-hidden="true"></span>
          Irakurtzen, batzen eta indexatzen. OCRarekin minutu batzuk behar izan ditzake.
        </span>
        <span v-else-if="problema && partes.length" class="estado aviso">{{ problema }}</span>
        <span class="botones">
          <button type="button" class="boton-secundario" :disabled="!!fase" @click="cerrar">Utzi</button>
          <button type="submit" class="boton-principal" :disabled="!!problema || !!fase">
            {{ fase ? 'Gehitzen…' : 'Gehitu' }}
          </button>
        </span>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.modal {
  width: min(640px, calc(100vw - 32px));
  max-height: calc(100vh - 48px);
  padding: 0;
  border: 1px solid var(--linea);
  border-radius: 10px;
  background: var(--hoja);
  color: var(--tinta);
  box-shadow: 0 20px 60px rgb(0 0 0 / 0.35);
}
.modal::backdrop {
  background: rgb(10 14 24 / 0.55);
  backdrop-filter: blur(2px);
}
.caja {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 20px 24px;
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
h2 {
  margin: 0;
  font: 600 1.25rem/1.3 var(--lectura);
}
h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 8px;
  font-size: 0.8125rem;
  font-weight: 700;
  color: var(--gris);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.num {
  display: inline-grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--acento-flojo);
  color: var(--acento);
  font-size: 0.6875rem;
}
.cerrar {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--gris);
  cursor: pointer;
}
.cerrar:hover:not(:disabled) {
  background: var(--papel);
  color: var(--tinta);
}
.cerrar svg {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
}

.soltar {
  position: relative;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding: 14px;
  border: 1.5px dashed var(--linea);
  border-radius: 8px;
  transition: border-color 0.15s, background-color 0.15s;
}
.soltar.activa {
  border-color: var(--acento);
  background: var(--acento-flojo);
}
.soltar input[type='file'] {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
}
.soltar input[type='file']:focus-visible + label {
  outline: 2px solid var(--acento);
  outline-offset: 2px;
}
.ayuda {
  color: var(--gris);
  font-size: 0.8125rem;
}

.partes {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  border: 1px solid var(--linea);
  border-radius: 8px;
  overflow: hidden;
}
.partes li {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  font-size: 0.875rem;
}
.partes li + li {
  border-top: 1px solid var(--linea);
}
.orden {
  width: 1.2em;
  color: var(--gris);
  font-size: 0.75rem;
  text-align: right;
}
.partes .nombre {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tam {
  color: var(--gris);
  font-size: 0.75rem;
  white-space: nowrap;
}
.mover {
  display: inline-flex;
  gap: 2px;
}
.mover button,
.partes .quitar {
  width: 24px;
  height: 24px;
  border: 1px solid var(--linea);
  border-radius: 4px;
  background: var(--papel);
  color: var(--tinta);
  font-size: 0.75rem;
  cursor: pointer;
}
.mover button:disabled {
  opacity: 0.35;
  cursor: default;
}
.partes .quitar:hover {
  border-color: var(--peligro);
  color: var(--peligro);
}
.tipo-fichero {
  flex: none;
  width: 34px;
  padding: 1px 0;
  border-radius: 3px;
  background: var(--gris);
  color: #fff;
  font: 700 0.5625rem/1.4 var(--interfaz);
  letter-spacing: 0.04em;
  text-align: center;
  text-transform: uppercase;
}
.ext-pdf {
  background: #c0392b;
}
.ext-docx {
  background: #2b5fb8;
}
.ext-md,
.ext-txt {
  background: #4b5a6e;
}
.nota {
  margin: 8px 0 0;
  color: var(--gris);
  font-size: 0.8125rem;
}
.cupo {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  color: var(--gris);
  font-size: 0.75rem;
}
.cupo .barra {
  width: 120px;
  height: 4px;
  border-radius: 2px;
  background: var(--linea);
  overflow: hidden;
}
.cupo .barra span {
  display: block;
  height: 100%;
  background: var(--acento);
}
.cupo.excedido {
  color: var(--peligro);
}
.cupo.excedido .barra span {
  background: var(--peligro);
}

.campo {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 12px;
  border: 1px solid var(--linea);
  border-radius: 6px;
  background: var(--papel);
  color: var(--tinta);
  font: inherit;
  font-size: 0.875rem;
}
.campo:focus {
  outline: 2px solid var(--acento);
  outline-offset: -1px;
}
.con-sufijo {
  display: flex;
  align-items: stretch;
}
.con-sufijo .campo {
  border-top-right-radius: 0;
  border-bottom-right-radius: 0;
}
.sufijo {
  display: grid;
  place-items: center;
  padding: 0 10px;
  border: 1px solid var(--linea);
  border-left: 0;
  border-radius: 0 6px 6px 0;
  background: var(--hoja);
  color: var(--gris);
  font: 0.8125rem var(--codigo);
}
.destino {
  margin: -4px 0 0;
  color: var(--gris);
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}
.destino code {
  color: var(--tinta);
  font: 0.75rem var(--codigo);
}
.error {
  margin: 0;
  padding: 8px 12px;
  border-left: 3px solid var(--peligro);
  color: var(--peligro);
  font-size: 0.875rem;
}

footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid var(--linea);
}
.estado {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 14rem;
  color: var(--gris);
  font-size: 0.8125rem;
}
.estado.aviso {
  color: var(--aviso);
}
.botones {
  display: flex;
  gap: 8px;
  margin-left: auto;
}
.boton-principal,
.boton-secundario {
  padding: 8px 16px;
  border-radius: 6px;
  font-size: 0.875rem;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.boton-principal {
  border: 0;
  background: var(--acento);
  color: var(--sobre-acento);
}
.boton-secundario {
  border: 1px solid var(--linea);
  background: none;
  color: var(--tinta);
}
.boton-secundario:hover:not(:disabled) {
  border-color: var(--acento);
  color: var(--acento);
}
button:disabled {
  opacity: 0.45;
  cursor: default;
}
.giro {
  width: 14px;
  height: 14px;
  border: 2px solid var(--linea);
  border-top-color: var(--acento);
  border-radius: 50%;
  animation: giro 0.8s linear infinite;
}
@keyframes giro {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .giro {
    animation-duration: 2.4s;
  }
}
</style>
