<script setup>
import { computed, onUnmounted, ref } from 'vue'

const props = defineProps({ salud: Object })
const emit = defineEmits(['cambio'])

const documentos = ref([])
const raiz = ref('')
// Carpetas plegadas. Por defecto todas abiertas: al abrir el panel se ve lo
// mismo que en la lista plana de antes, y quien quiera pliega.
const plegadas = ref(new Set())
const ficheros = ref([])
const tipo = ref('')
const subiendo = ref(false)
const resultados = ref([])
const error = ref(null)
const arrastrando = ref(false)
const input = ref(null)
const escaneo = ref(null)
let sonda = null

const aceptadas = computed(() => props.salud?.accepted?.join(', ') || '')
const pendientes = computed(() => props.salud?.embeddings?.pending || 0)
const modoFichero = computed(() => props.salud?.link_mode === 'file')
// Ruta que se está mostrando para copiar: {id, ruta, copiada}.
const rutaMostrada = ref(null)

/**
 * Los navegadores no abren file:// desde http, así que se MUESTRA la ruta
 * (seleccionable) y se intenta además el portapapeles. Mostrarla siempre, y no
 * solo si el portapapeles falla: un clic sin efecto visible es peor que nada.
 */
async function mostrarRuta(doc) {
  const ruta = doc.local_path || doc.file_url
  rutaMostrada.value = { id: doc.id, ruta, copiada: false }
  try {
    await navigator.clipboard.writeText(ruta)
    if (rutaMostrada.value?.id === doc.id) rutaMostrada.value.copiada = true
  } catch {
    // se queda visible para copiarla a mano
  }
}
const limite = computed(() => props.salud?.max_upload_mb ?? '?')

async function cargar() {
  try {
    const datos = await (await fetch('documents')).json()
    documentos.value = datos.documents
    raiz.value = datos.root || ''
  } catch (e) {
    error.value = 'no se pudo leer la lista de documentos'
  }
}

/**
 * Convierte las rutas relativas en filas de árbol ya ordenadas y aplanadas:
 * carpetas primero, alfabético, y con su profundidad. Se aplana a propósito en
 * lugar de usar un componente recursivo — el pintado queda en un v-for simple
 * y el estado de plegado vive en un único Set.
 */
const filas = computed(() => {
  const arbol = { carpetas: new Map(), ficheros: [] }

  for (const doc of documentos.value) {
    const partes = (doc.path || doc.title).split('/')
    const nombre = partes.pop()
    let nodo = arbol
    for (const parte of partes) {
      if (!nodo.carpetas.has(parte)) {
        nodo.carpetas.set(parte, { carpetas: new Map(), ficheros: [] })
      }
      nodo = nodo.carpetas.get(parte)
    }
    nodo.ficheros.push({ ...doc, nombre })
  }

  const salida = []
  const recorrer = (nodo, prefijo, profundidad) => {
    const nombres = [...nodo.carpetas.keys()].sort((a, b) => a.localeCompare(b))
    for (const nombre of nombres) {
      const hijo = nodo.carpetas.get(nombre)
      const ruta = prefijo ? `${prefijo}/${nombre}` : nombre
      const dentro = contar(hijo)
      salida.push({
        tipo: 'carpeta', nombre, ruta, profundidad,
        docs: dentro.docs, fragmentos: dentro.fragmentos,
        plegada: plegadas.value.has(ruta),
      })
      if (!plegadas.value.has(ruta)) recorrer(hijo, ruta, profundidad + 1)
    }
    for (const doc of [...nodo.ficheros].sort((a, b) => a.nombre.localeCompare(b.nombre))) {
      salida.push({ tipo: 'fichero', profundidad, doc })
    }
  }
  recorrer(arbol, '', 0)
  return salida
})

function contar(nodo) {
  let docs = nodo.ficheros.length
  let fragmentos = nodo.ficheros.reduce((n, d) => n + (d.chunks || 0), 0)
  for (const hijo of nodo.carpetas.values()) {
    const dentro = contar(hijo)
    docs += dentro.docs
    fragmentos += dentro.fragmentos
  }
  return { docs, fragmentos }
}

function alternarCarpeta(ruta) {
  const nuevas = new Set(plegadas.value)
  nuevas.has(ruta) ? nuevas.delete(ruta) : nuevas.add(ruta)
  plegadas.value = nuevas  // se reemplaza el Set: Vue no ve mutaciones dentro
}
cargar()

function elegir(lista) {
  resultados.value = []
  error.value = null
  ficheros.value = Array.from(lista || [])
}

function soltar(evento) {
  arrastrando.value = false
  elegir(evento.dataTransfer.files)
}

async function subir() {
  if (!ficheros.value.length || subiendo.value) return
  subiendo.value = true
  error.value = null
  const cuerpo = new FormData()
  ficheros.value.forEach((f) => cuerpo.append('files', f))
  if (tipo.value.trim()) cuerpo.append('doc_type', tipo.value.trim())

  try {
    const res = await fetch('ingest', { method: 'POST', body: cuerpo })
    const datos = await res.json()
    if (!res.ok) throw new Error(datos.detail || `el servidor devolvió ${res.status}`)
    resultados.value = datos.results
    ficheros.value = []
    // La vectorización va en segundo plano: se vuelve a preguntar por el
    // estado un rato después para que el aviso de "pendientes" se actualice.
    setTimeout(() => emit('cambio'), 4000)
    if (input.value) input.value.value = ''
    await cargar()
    emit('cambio')
  } catch (e) {
    error.value = e.message
  } finally {
    subiendo.value = false
  }
}

/**
 * Escanea DOCS_PATH y sus subcarpetas. El servidor responde al momento y
 * trabaja en segundo plano, así que se pregunta por el avance cada segundo:
 * un escaneo grande son minutos entre extraer texto y vectorizar.
 */
async function escanear() {
  error.value = null
  resultados.value = []
  try {
    const res = await fetch('scan', { method: 'POST' })
    const datos = await res.json()
    if (!res.ok) throw new Error(datos.detail || `el servidor devolvió ${res.status}`)
    escaneo.value = { running: true, processed: 0, total: 0, path: datos.path }
    vigilar()
  } catch (e) {
    error.value = e.message
  }
}

function vigilar() {
  clearInterval(sonda)
  sonda = setInterval(async () => {
    try {
      escaneo.value = await (await fetch('scan')).json()
      if (!escaneo.value.running) {
        clearInterval(sonda)
        sonda = null
        await cargar()
        emit('cambio')
      }
    } catch {
      clearInterval(sonda)
      sonda = null
    }
  }, 1000)
}

onUnmounted(() => clearInterval(sonda))

async function quitar(doc) {
  if (!confirm(`¿Quitar «${doc.title}» del índice? El fichero no se borra.`)) return
  await fetch(`documents/${doc.id}`, { method: 'DELETE' })
  await cargar()
  emit('cambio')
}

const ETIQUETAS = {
  ingested: 'incorporado',
  skipped: 'ya estaba (mismo contenido)',
  relocated: 'ya estaba, ruta actualizada',
  rejected: 'rechazado',
  failed: 'sin texto extraíble',
}
</script>

<template>
  <section class="panel">
    <div
      class="zona"
      :class="{ activa: arrastrando }"
      @dragover.prevent="arrastrando = true"
      @dragleave.prevent="arrastrando = false"
      @drop.prevent="soltar"
    >
      <input
        ref="input"
        id="ficheros"
        type="file"
        multiple
        :accept="props.salud?.accepted?.join(',')"
        @change="elegir($event.target.files)"
      />
      <label class="elegir" for="ficheros">Elegir ficheros</label>
      <p v-if="ficheros.length" class="elegidos">
        {{ ficheros.map((f) => f.name).join(', ') }}
      </p>
      <p class="ayuda">
        Arrastra aquí los documentos o selecciónalos. Admitidos:
        {{ aceptadas }} · máximo {{ limite }} MB por fichero.
      </p>
    </div>

    <div class="acciones">
      <button
        class="escanear"
        :disabled="escaneo?.running"
        title="Busca ficheros nuevos en la carpeta de documentación y los incorpora"
        @click="escanear"
      >
        {{ escaneo?.running ? 'escaneando…' : 'Escanear carpeta' }}
      </button>
      <input
        v-model="tipo"
        class="tipo"
        type="text"
        placeholder="tipo (convenio, manual…) — opcional"
      />
      <button :disabled="!ficheros.length || subiendo" @click="subir">
        {{ subiendo ? 'incorporando…' : `Incorporar${ficheros.length ? ` (${ficheros.length})` : ''}` }}
      </button>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="escaneo" class="escaneo">
      <p>
        <template v-if="escaneo.running">
          Escaneando {{ escaneo.path }} —
          {{ escaneo.processed }} de {{ escaneo.total }}
          <template v-if="escaneo.current"> · {{ escaneo.current }}</template>
        </template>
        <template v-else-if="escaneo.error">Error: {{ escaneo.error }}</template>
        <template v-else>
          Escaneo terminado: {{ escaneo.ingested }} incorporado{{ escaneo.ingested === 1 ? '' : 's' }},
          {{ escaneo.skipped }} ya estaba{{ escaneo.skipped === 1 ? '' : 'n' }},
          <template v-if="escaneo.relocated">
            {{ escaneo.relocated }} con la ruta actualizada,
          </template>
          {{ escaneo.failed }} sin texto
          <template v-if="escaneo.vectorized">
            · {{ escaneo.vectorized }} fragmentos vectorizados
          </template>
        </template>
      </p>
      <ul v-if="escaneo.results?.length">
        <li v-for="r in escaneo.results" :key="r.file" :class="r.status">
          {{ r.file }} — {{ ETIQUETAS[r.status] || r.status }}
        </li>
      </ul>
    </div>

    <p v-if="pendientes" class="pendiente">
      {{ pendientes }}
      {{ pendientes === 1 ? 'fragmento' : 'fragmentos' }} pendiente{{ pendientes === 1 ? '' : 's' }}
      de indexar: ya se encuentran por texto, pero todavía no por significado.
      Tarda unos minutos en un documento largo.
    </p>

    <ul v-if="resultados.length" class="resultados">
      <li v-for="r in resultados" :key="r.file" :class="r.status">
        <span class="nombre">{{ r.file }}</span>
        <span class="estado">{{ ETIQUETAS[r.status] || r.status }}</span>
        <span v-if="r.detail" class="detalle">{{ r.detail }}</span>
      </li>
    </ul>

    <h2>Documentos consultables</h2>
    <p v-if="raiz" class="ayuda raiz">{{ raiz }}</p>
    <p v-if="!documentos.length" class="ayuda">
      Todavía no hay nada indexado.
    </p>
    <ul v-else class="arbol">
      <li
        v-for="fila in filas"
        :key="fila.tipo === 'carpeta' ? `d:${fila.ruta}` : `f:${fila.doc.id}`"
        :style="{ paddingLeft: `${fila.profundidad * 16}px` }"
      >
        <template v-if="fila.tipo === 'carpeta'">
          <button class="carpeta" @click="alternarCarpeta(fila.ruta)">
            <span class="flecha">{{ fila.plegada ? '▸' : '▾' }}</span>
            {{ fila.nombre }}
            <span class="meta">
              {{ fila.docs }} {{ fila.docs === 1 ? 'documento' : 'documentos' }} ·
              {{ fila.fragmentos }} fragmentos
            </span>
          </button>
        </template>
        <template v-else>
          <span class="fichero">
            <a
              :href="modoFichero ? fila.doc.file_url : `documents/${fila.doc.id}/original`"
              :title="fila.doc.local_path || ''"
              target="_blank"
              @click="modoFichero && ($event.preventDefault(), mostrarRuta(fila.doc))"
            >
              {{ fila.doc.nombre }}
            </a>
            <span v-if="rutaMostrada?.id === fila.doc.id" class="copiada">{{
              rutaMostrada.copiada ? 'ruta copiada' : 'copia la ruta:'
            }}</span>
            <a
              v-if="modoFichero"
              class="via-app"
              :href="`documents/${fila.doc.id}/original`"
              target="_blank"
              title="Abrir en el navegador, servido por la aplicación"
              >abrir</a
            >
            <span v-if="fila.doc.superseded" class="sustituido">sustituido</span>
            <span v-if="fila.doc.ocr" class="etiqueta" title="Texto obtenido por OCR">OCR</span>
            <span class="meta">
              {{ fila.doc.chunks }}
              {{ fila.doc.chunks === 1 ? 'fragmento' : 'fragmentos' }}
              <template v-if="fila.doc.doc_type"> · {{ fila.doc.doc_type }}</template>
            </span>
            <button class="quitar" @click="quitar(fila.doc)">quitar</button>
            <input
              v-if="rutaMostrada?.id === fila.doc.id"
              class="ruta"
              readonly
              :value="rutaMostrada.ruta"
              @focus="$event.target.select()"
            />
          </span>
        </template>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.panel {
  border: 1px solid var(--borde);
  border-radius: var(--radio);
  background: var(--panel);
  padding: 16px;
  margin: 16px 0 4px;
}

.zona {
  position: relative;
  border: 1px dashed var(--borde);
  border-radius: var(--radio);
  padding: 14px;
  text-align: center;
}
.zona.activa {
  border-color: var(--acento);
  background: var(--acento-flojo);
}
/* El control nativo se oculta: su texto no es traducible y desentona. */
.zona input[type='file'] {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
}
.elegir {
  display: inline-block;
  padding: 7px 14px;
  border: 1px solid var(--borde);
  border-radius: var(--radio);
  background: var(--fondo);
  cursor: pointer;
  font-size: 13.5px;
}
.elegir:hover {
  border-color: var(--acento);
}
.zona input[type='file']:focus-visible + .elegir {
  outline: 2px solid var(--acento);
  outline-offset: 2px;
}
.elegidos {
  margin: 8px 0 0;
  font-size: 12.5px;
  word-break: break-word;
}

.ayuda {
  color: var(--suave);
  font-size: 12.5px;
  margin: 8px 0 0;
}

.acciones {
  display: flex;
  gap: 8px;
  margin-top: 12px;
}
.tipo {
  flex: 1;
  padding: 8px 10px;
  border: 1px solid var(--borde);
  border-radius: var(--radio);
  background: var(--fondo);
}
.escaneo {
  margin-top: 12px;
  font-size: 12.5px;
  color: var(--suave);
}
.escaneo ul {
  list-style: none;
  padding: 0;
  margin: 6px 0 0;
  max-height: 140px;
  overflow-y: auto;
}
.escaneo li.failed {
  color: var(--aviso);
}
.acciones button {
  padding: 8px 16px;
  border: 0;
  border-radius: var(--radio);
  background: var(--acento);
  color: #fff;
  cursor: pointer;
}
.acciones button:disabled {
  opacity: 0.45;
  cursor: default;
}

/* Secundario: la acción principal del panel es Incorporar. */
.acciones button.escanear {
  padding: 8px 14px;
  border: 1px solid var(--borde);
  border-radius: var(--radio);
  background: var(--fondo);
  color: inherit;
  cursor: pointer;
  white-space: nowrap;
}
.acciones button.escanear:hover:not(:disabled) {
  border-color: var(--acento);
  color: var(--acento);
}
.acciones button.escanear:disabled {
  opacity: 0.55;
  cursor: default;
}


.error {
  color: #a4322a;
  font-size: 13px;
}
.pendiente {
  margin: 10px 0 0;
  padding: 8px 10px;
  border-left: 3px solid var(--aviso);
  color: var(--aviso);
  font-size: 12.5px;
}

.resultados {
  list-style: none;
  padding: 0;
  margin: 12px 0 0;
  font-size: 13px;
}
.resultados li {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  padding: 3px 0;
}
.resultados .nombre {
  font-weight: 600;
}
.resultados .estado {
  color: var(--suave);
}
.resultados li.rejected .estado,
.resultados li.failed .estado {
  color: var(--aviso);
}
.resultados .detalle {
  color: var(--suave);
  flex-basis: 100%;
}

h2 {
  font-size: 13px;
  font-weight: 600;
  color: var(--suave);
  margin: 20px 0 8px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.raiz {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  margin-bottom: 6px;
}
.arbol {
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 13.5px;
  max-height: 320px;
  overflow-y: auto;
}
.arbol li {
  padding: 3px 0;
  border-top: 1px solid var(--borde);
}
.arbol li:first-child {
  border-top: 0;
}
.carpeta {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  background: none;
  border: 0;
  padding: 2px 0;
  font: inherit;
  color: inherit;
  cursor: pointer;
  font-weight: 600;
}
.carpeta:hover {
  color: var(--acento);
}
.fichero {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.fichero a {
  color: var(--acento);
  text-decoration: none;
}
.fichero a:hover {
  text-decoration: underline;
}
.copiada {
  color: var(--acento);
  font-size: 11.5px;
}
.ruta {
  flex-basis: 100%;
  margin: 3px 0;
  padding: 4px 6px;
  border: 1px solid var(--acento);
  border-radius: 5px;
  background: var(--fondo);
  color: inherit;
  font: 11.5px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace;
}
.via-app {
  font-size: 11.5px;
  color: var(--suave) !important;
}
.etiqueta {
  font-size: 10.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--acento-flojo);
  color: var(--acento);
}
.meta {
  color: var(--suave);
  white-space: nowrap;
}
.sustituido {
  margin-left: 8px;
  font-size: 11px;
  color: var(--aviso);
}
.quitar {
  background: none;
  border: 0;
  color: var(--suave);
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
  padding: 0;
}
.quitar:hover {
  color: #a4322a;
}
</style>
