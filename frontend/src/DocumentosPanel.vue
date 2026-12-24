<script setup>
import { computed, onUnmounted, ref } from 'vue'
import IncorporarModal from './IncorporarModal.vue'

const props = defineProps({ salud: Object })
const emit = defineEmits(['cambio'])

// Todo lo que hay en la carpeta de documentos, cruzado con el indice.
const nodos = ref([])
const raiz = ref('')
const raizExiste = ref(true)
const raizCopiada = ref(false)
const filtro = ref('')
// Filtro por estado al pulsar un contador del resumen; null = todos.
const soloEstado = ref(null)
// Carpetas desplegadas. Por defecto ninguna: el árbol aparece siempre
// plegado y cada cual abre lo que quiere ver.
const abiertas = ref(new Set())
const modalAbierto = ref(false)
// Aviso tras incorporar: {tipo: 'ok' | 'repetido', texto, ruta}
const incorporado = ref(null)
const error = ref(null)
const escaneo = ref(null)
let sonda = null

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
const tooltipEscaneo = computed(() => {
  const ruta = props.salud?.docs_path_display || props.salud?.docs_path
  return ruta
    ? `${ruta} eta bere azpikarpetak eskaneatzen ditu, eta fitxategi berriak gehitzen ditu`
    : 'Dokumentazio-karpetan fitxategi berriak bilatu eta gehitzen ditu'
})
const limite = computed(() => props.salud?.max_upload_mb ?? '?')

async function cargar() {
  try {
    const datos = await (await fetch('documents/tree')).json()
    nodos.value = datos.nodes || []
    raiz.value = datos.root || ''
    raizExiste.value = datos.exists !== false
  } catch (e) {
    error.value = 'Ezin izan da dokumentuen karpeta irakurri'
  }
}

/** Estado de un fichero, para el punto de color, el filtro y el resumen. */
function estadoDe(n) {
  if (n.doc && !n.on_disk) return 'huerfano'
  if (n.doc) return 'indexado'
  if (n.supported) return 'pendiente'
  return 'ajeno'
}
const ESTADOS = {
  indexado: { texto: 'Indexatuta', plural: 'indexatuta', ayuda: 'Kontsulta daiteke' },
  pendiente: {
    texto: 'Indexatu gabe',
    plural: 'indexatu gabe',
    ayuda: 'Formatu onartua, oraindik gehitu gabe: sakatu «Karpeta eskaneatu»',
  },
  ajeno: { texto: 'Onartu gabea', plural: 'onartu gabe', ayuda: 'Aplikazioak irakurtzen ez duen formatua' },
  huerfano: {
    texto: 'Ez dago karpetan',
    plural: 'ez daude karpetan',
    ayuda: 'Indizean jarraitzen du, baina fitxategia lekuz aldatu edo ezabatu da',
  },
}

const resumen = computed(() => {
  const r = { indexado: 0, pendiente: 0, ajeno: 0, huerfano: 0, carpetas: 0 }
  for (const n of nodos.value) {
    if (n.kind === 'dir') r.carpetas++
    else r[estadoDe(n)]++
  }
  return r
})

function extension(nombre) {
  const i = nombre.lastIndexOf('.')
  return i > 0 ? nombre.slice(i + 1).toLowerCase() : ''
}

function tamano(bytes) {
  if (bytes == null) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} kB`
  return `${(bytes / 1024 ** 2).toFixed(1).replace('.', ',')} MB`
}

/**
 * Árbol a partir de la lista plana de rutas, aplanado otra vez en filas ya
 * ordenadas (carpetas primero, alfabético) con su profundidad: el pintado queda
 * en un v-for simple y el plegado vive en un único Set.
 */
const filas = computed(() => {
  const nuevo = () => ({ carpetas: new Map(), ficheros: [] })
  const arbol = nuevo()
  const carpetaDe = (partes) => {
    let nodo = arbol
    for (const parte of partes) {
      if (!nodo.carpetas.has(parte)) nodo.carpetas.set(parte, nuevo())
      nodo = nodo.carpetas.get(parte)
    }
    return nodo
  }
  const texto = filtro.value.trim().toLowerCase()

  for (const n of nodos.value) {
    const partes = n.path.split('/')
    if (n.kind === 'dir') {
      if (!texto) carpetaDe(partes)
      continue
    }
    const estado = estadoDe(n)
    if (soloEstado.value && soloEstado.value !== estado) continue
    if (texto && !n.path.toLowerCase().includes(texto)) continue
    const nombre = partes.pop()
    carpetaDe(partes).ficheros.push({ ...n, nombre, estado, ext: extension(nombre) })
  }

  const filtrando = !!(texto || soloEstado.value)
  const salida = []
  const recorrer = (nodo, prefijo, guias) => {
    const nombres = [...nodo.carpetas.keys()].sort((a, b) => a.localeCompare(b, 'es'))
    const ficheros = [...nodo.ficheros].sort((a, b) => a.nombre.localeCompare(b.nombre, 'es'))
    const total = nombres.length + ficheros.length
    let k = 0
    for (const nombre of nombres) {
      const hijo = nodo.carpetas.get(nombre)
      const ruta = prefijo ? `${prefijo}/${nombre}` : nombre
      const dentro = contar(hijo)
      if (filtrando && !dentro.total) continue
      const ultimo = ++k === total
      // Filtrando se despliega todo: lo que se busca no puede quedar plegado.
      const abierta = filtrando || abiertas.value.has(ruta)
      salida.push({ tipo: 'carpeta', nombre, ruta, guias, ultimo, abierta, ...dentro })
      if (abierta) recorrer(hijo, ruta, [...guias, !ultimo])
    }
    for (const f of ficheros) {
      salida.push({ tipo: 'fichero', guias, ultimo: ++k === total, f })
    }
  }
  recorrer(arbol, '', [])
  return salida
})

function contar(nodo) {
  const r = { total: 0, indexados: 0, fragmentos: 0 }
  for (const f of nodo.ficheros) {
    r.total++
    if (f.doc) {
      r.indexados++
      r.fragmentos += f.doc.chunks || 0
    }
  }
  for (const hijo of nodo.carpetas.values()) {
    const d = contar(hijo)
    r.total += d.total
    r.indexados += d.indexados
    r.fragmentos += d.fragmentos
  }
  return r
}

function alternarCarpeta(ruta) {
  const nuevas = new Set(abiertas.value)
  nuevas.has(ruta) ? nuevas.delete(ruta) : nuevas.add(ruta)
  abiertas.value = nuevas  // se reemplaza el Set: Vue no ve mutaciones dentro
}
function plegarTodo(plegar) {
  abiertas.value = new Set(
    !plegar ? nodos.value.filter((n) => n.kind === 'dir').map((n) => n.path) : [],
  )
}
function alternarEstado(estado) {
  soloEstado.value = soloEstado.value === estado ? null : estado
}

async function copiarRaiz() {
  try {
    await navigator.clipboard.writeText(raiz.value)
    raizCopiada.value = true
    setTimeout(() => (raizCopiada.value = false), 1500)
  } catch {
    // sin portapapeles (http sin localhost): la ruta se puede seleccionar
  }
}
cargar()

const carpetas = computed(() =>
  nodos.value
    .filter((n) => n.kind === 'dir')
    .map((n) => n.path)
    .sort((a, b) => a.localeCompare(b, 'es')),
)

function abrirModal() {
  incorporado.value = null
  error.value = null
  modalAbierto.value = true
}

async function alIncorporar(datos) {
  modalAbierto.value = false
  incorporado.value =
    datos.status === 'skipped'
      ? { tipo: 'repetido', texto: `Ez da gehitu: ${datos.detail}.` }
      : {
          tipo: 'ok',
          texto: `Gehituta: ${datos.path} (${datos.document?.chunks ?? 0} zati). Testuz bilatu daiteke dagoeneko; esanahizko bilaketa minutu batzuk barru egongo da prest.`,
          ruta: datos.path,
        }
  await cargar()
  emit('cambio')
  // La vectorización va en segundo plano: se vuelve a preguntar después.
  setTimeout(() => emit('cambio'), 4000)
}

// Fecha en edición: {id, valor (yyyy-mm-dd), guardando}. Una a la vez.
const editandoFecha = ref(null)
// Enfoca el campo de fecha al aparecer, para poder escribir sin otro clic.
const vFocus = { mounted: (el) => el.focus() }

function editarFecha(doc) {
  editandoFecha.value = { id: doc.id, valor: doc.document_date?.slice(0, 10) || '', guardando: false }
}

async function guardarFecha(doc) {
  const edicion = editandoFecha.value
  if (!edicion || edicion.id !== doc.id || edicion.guardando) return
  const nueva = edicion.valor || null
  if (nueva === (doc.document_date?.slice(0, 10) || null)) {
    editandoFecha.value = null
    return
  }
  edicion.guardando = true
  try {
    const res = await fetch(`documents/${doc.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document_date: nueva }),
    })
    const datos = await res.json()
    if (!res.ok) throw new Error(datos.detail || `zerbitzariak ${res.status} itzuli du`)
    // Se actualiza en el sitio: recargar el árbol entero por una fecha sobra.
    doc.document_date = datos.document_date
    doc.date_source = datos.date_source
    editandoFecha.value = null
  } catch (e) {
    error.value = `Ezin izan da data aldatu: ${e.message}`
    edicion.guardando = false
  }
}

// De dónde salió la fecha. Las dos últimas dicen cuándo se creó el FICHERO,
// no el documento: se marcan como aproximadas.
const ORIGEN_FECHA = {
  texto: 'dokumentuan idatzita',
  nombre: 'fitxategiaren izenetik aterata',
  foto: 'argazkia atera zen eguna',
  metadatos: 'fitxategiaren metadatuetatik aterata (gutxi gorabeherakoa)',
  fichero: 'fitxategiaren aldaketa-data (gutxi gorabeherakoa)',
  manual: 'eskuz zuzenduta',
}
const APROXIMADAS = new Set(['metadatos', 'fichero'])

function tituloFecha(doc) {
  const partes = doc.document_date
    ? [`Dokumentuaren data: ${fecha(doc.document_date)}, ${ORIGEN_FECHA[doc.date_source] || 'jatorri ezezaguna'}`]
    : ['Dokumentuak ez du datarik']
  partes.push(`gehitze-data: ${fecha(doc.ingested_at)}`)
  return `${partes.join(' · ')}. Sakatu zuzentzeko.`
}

function fecha(valor) {
  if (!valor) return ''
  const [a, m, d] = String(valor).slice(0, 10).split('-')
  return `${a}/${m}/${d}`
}

/**
 * Escanea DOCS_PATH y sus subcarpetas. El servidor responde al momento y
 * trabaja en segundo plano, así que se pregunta por el avance cada segundo:
 * un escaneo grande son minutos entre extraer texto y vectorizar.
 */
async function escanear() {
  error.value = null
  incorporado.value = null
  try {
    const res = await fetch('scan', { method: 'POST' })
    const datos = await res.json()
    if (!res.ok) throw new Error(datos.detail || `zerbitzariak ${res.status} itzuli du`)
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
  if (!confirm(`«${doc.title}» indizetik kendu? Fitxategia ez da ezabatzen.`)) return
  await fetch(`documents/${doc.id}`, { method: 'DELETE' })
  await cargar()
  emit('cambio')
}

const ETIQUETAS = {
  ingested: 'gehituta',
  skipped: 'lehendik zegoen (eduki bera)',
  relocated: 'lehendik zegoen, bidea eguneratuta',
  rejected: 'baztertuta',
  failed: 'ezin izan da testurik atera',
}
</script>

<template>
  <section class="panel">
    <div class="acciones">
      <button class="incorporar" @click="abrirModal">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
        Dokumentua gehitu
      </button>
      <button
        class="escanear"
        :disabled="escaneo?.running"
        :title="tooltipEscaneo"
        @click="escanear"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v4.5h-4.5" />
        </svg>
        {{ escaneo?.running ? 'Eskaneatzen…' : 'Karpeta eskaneatu' }}
      </button>
      <span class="ayuda limite">PDF, DOCX, TXT edo MD · gehienez {{ limite }} MB dokumentuko</span>
    </div>

    <IncorporarModal
      :abierto="modalAbierto"
      :carpetas="carpetas"
      :raiz="raiz"
      :limite-mb="Number(limite) || 100"
      @cerrar="modalAbierto = false"
      @incorporado="alIncorporar"
    />

    <p v-if="incorporado" class="aviso-incorporado" :class="incorporado.tipo" role="status">
      {{ incorporado.texto }}
    </p>
    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="escaneo" class="escaneo">
      <p>
        <template v-if="escaneo.running">
          {{ escaneo.path }} eskaneatzen: {{ escaneo.processed }}/{{
            escaneo.total
          }}<template v-if="escaneo.current">, orain: {{ escaneo.current }}</template>
        </template>
        <template v-else-if="escaneo.error">Errorea: {{ escaneo.error }}</template>
        <template v-else>
          Eskaneatzea amaituta · gehituak: {{ escaneo.ingested }} · lehendik
          zeudenak: {{ escaneo.skipped }}
          <template v-if="escaneo.relocated">
            · bidea eguneratuta: {{ escaneo.relocated }}
          </template>
          · testurik gabe: {{ escaneo.failed }}
          <template v-if="escaneo.vectorized">
            · esanahiz indexatutako zatiak: {{ escaneo.vectorized }}
          </template>
        </template>
      </p>
      <ul v-if="escaneo.results?.length">
        <li v-for="r in escaneo.results" :key="r.file" :class="r.status">
          <span class="nombre">{{ r.file }}</span>
          <span class="estado">{{ ETIQUETAS[r.status] || r.status }}</span>
        </li>
      </ul>
    </div>

    <p v-if="pendientes" class="pendiente">
      Indexatzeko dauden zatiak: {{ pendientes }}. Testuz bilatu daitezke
      dagoeneko, baina oraindik ez esanahiz. Dokumentu luze batean minutu batzuk
      behar dira.
    </p>


    <div class="cabecera">
      <h2>Kontsulta daitezkeen dokumentuak</h2>
      <div class="plegado" v-if="resumen.carpetas">
        <button @click="plegarTodo(false)">Dena zabaldu</button>
        <button @click="plegarTodo(true)">Dena tolestu</button>
      </div>
    </div>

    <div v-if="raiz" class="origen" :title="`Jatorrizko karpeta: ${raiz}`">
      <svg class="ico-carpeta abierta" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2h8.8A1.5 1.5 0 0 1 21 9.5v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" />
      </svg>
      <code>{{ raiz }}</code>
      <button class="copiar" @click="copiarRaiz">{{ raizCopiada ? 'Kopiatuta' : 'Bidea kopiatu' }}</button>
    </div>
    <p v-if="!raizExiste" class="error">{{ raiz }} karpeta ez dago, edo ezin da atzitu.</p>

    <div v-if="nodos.length" class="herramientas">
      <div class="contadores" role="group" aria-label="Egoeraren arabera iragazi">
        <button
          v-for="(info, estado) in ESTADOS"
          v-show="resumen[estado]"
          :key="estado"
          class="contador"
          :class="[`est-${estado}`, { activo: soloEstado === estado }]"
          :title="info.ayuda"
          :aria-pressed="soloEstado === estado"
          @click="alternarEstado(estado)"
        >
          <span class="punto" aria-hidden="true"></span>
          <strong>{{ resumen[estado] }}</strong>
          {{ resumen[estado] === 1 ? info.texto.toLowerCase() : info.plural }}
        </button>
      </div>
      <input
        v-model="filtro"
        class="buscar"
        type="search"
        placeholder="Izenaren arabera iragazi…"
        aria-label="Fitxategiak izenaren arabera iragazi"
      />
    </div>

    <p v-if="!nodos.length" class="ayuda vacio">
      Karpeta hutsik dago. Gehitu dokumentuak «Dokumentua gehitu» botoiarekin, edo
      kopiatu karpetara eta sakatu «Karpeta eskaneatu».
    </p>
    <p v-else-if="!filas.length" class="ayuda vacio">Ez dago iragazkiarekin bat datorren ezer.</p>

    <ul v-else class="arbol" role="tree">
      <li
        v-for="fila in filas"
        :key="fila.tipo === 'carpeta' ? `d:${fila.ruta}` : `f:${fila.f.path}`"
        :class="['fila', `fila-${fila.tipo}`, fila.tipo === 'fichero' ? `est-${fila.f.estado}` : '']"
        role="treeitem"
        :aria-expanded="fila.tipo === 'carpeta' ? fila.abierta : undefined"
      >
        <!-- Guías: una columna por nivel, con línea si el ancestro sigue. -->
        <span v-for="(sigue, g) in fila.guias" :key="g" class="guia" :class="{ sigue }"></span>
        <span class="rama" :class="{ ultimo: fila.ultimo }"></span>

        <template v-if="fila.tipo === 'carpeta'">
          <button class="carpeta" @click="alternarCarpeta(fila.ruta)">
            <svg class="ico-carpeta" :class="{ abierta: fila.abierta }" viewBox="0 0 24 24" aria-hidden="true">
              <path v-if="fila.abierta" d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2h8.8A1.5 1.5 0 0 1 21 9.5V11H7.2a1.5 1.5 0 0 0-1.4 1L3.6 18.4M3.6 18.4 6 12.2A1.5 1.5 0 0 1 7.4 11.3h14.1l-2.3 6.7A1.5 1.5 0 0 1 17.8 19H4.5a1 1 0 0 1-.9-.6z" />
              <path v-else d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2h8.8A1.5 1.5 0 0 1 21 9.5v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" />
            </svg>
            <span class="nombre-carpeta">{{ fila.nombre }}</span>
          </button>
          <span class="meta">
            {{ fila.indexados }}/{{ fila.total }} indexatuta<template v-if="fila.fragmentos">
              · {{ fila.fragmentos.toLocaleString('de-DE') }} zati</template>
          </span>
          <span class="barra" :title="`Indexatutako fitxategiak: ${fila.indexados}/${fila.total}`">
            <span :style="{ width: `${fila.total ? (100 * fila.indexados) / fila.total : 0}%` }"></span>
          </span>
        </template>

        <template v-else>
          <span class="tipo-fichero" :class="`ext-${fila.f.ext}`" aria-hidden="true">{{
            (fila.f.ext || '?').slice(0, 4)
          }}</span>
          <span class="punto" :title="ESTADOS[fila.f.estado].ayuda" :aria-label="ESTADOS[fila.f.estado].texto"></span>
          <span class="cuerpo">
            <a
              v-if="fila.f.doc"
              class="nombre-fichero"
              :href="modoFichero ? fila.f.doc.file_url : `documents/${fila.f.doc.id}/original`"
              :title="`${raiz}/${fila.f.path}`"
              target="_blank"
              @click="modoFichero && ($event.preventDefault(), mostrarRuta(fila.f.doc))"
              >{{ fila.f.nombre }}</a
            >
            <span v-else class="nombre-fichero" :title="`${raiz}/${fila.f.path}`">{{ fila.f.nombre }}</span>

            <span v-if="fila.f.doc?.ocr" class="etiqueta" title="OCR bidez lortutako testua">OCR</span>
            <span v-if="fila.f.doc?.superseded" class="etiqueta aviso">Ordezkatuta</span>
            <span v-if="fila.f.estado !== 'indexado'" class="estado-texto">{{ ESTADOS[fila.f.estado].texto }}</span>

            <span class="meta">
              <template v-if="fila.f.doc">
                <input
                  v-if="editandoFecha?.id === fila.f.doc.id"
                  v-model="editandoFecha.valor"
                  v-focus
                  class="editar-fecha"
                  type="date"
                  aria-label="Dokumentuaren data"
                  :disabled="editandoFecha.guardando"
                  @keydown.enter.prevent="guardarFecha(fila.f.doc)"
                  @keydown.esc.prevent="editandoFecha = null"
                  @blur="guardarFecha(fila.f.doc)"
                /><button
                  v-else
                  class="fecha"
                  :class="{
                    sin: !fila.f.doc.document_date,
                    aproximada: APROXIMADAS.has(fila.f.doc.date_source),
                  }"
                  :title="tituloFecha(fila.f.doc)"
                  @click="editarFecha(fila.f.doc)"
                >
                  {{ fila.f.doc.document_date ? fecha(fila.f.doc.document_date) : 'datarik gabe' }}
                  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4" /></svg></button
                > · {{ fila.f.doc.chunks }} zati<template
                  v-if="fila.f.doc.page_count > 1"> · {{ fila.f.doc.page_count }} orrialde</template>
              </template>
              <template v-if="fila.f.size != null">
                <template v-if="fila.f.doc"> · </template>{{ tamano(fila.f.size) }}
              </template>
            </span>

            <span v-if="fila.f.doc" class="acciones-fichero">
              <span v-if="rutaMostrada?.id === fila.f.doc.id" class="copiada">{{
                rutaMostrada.copiada ? 'Bidea kopiatuta' : 'Kopiatu bidea:'
              }}</span>
              <a
                v-if="modoFichero"
                class="via-app"
                :href="`documents/${fila.f.doc.id}/original`"
                target="_blank"
                title="Nabigatzailean ireki, aplikazioak zerbitzatuta"
                >Ireki</a
              >
              <button class="quitar" @click="quitar(fila.f.doc)">Indizetik kendu</button>
            </span>
            <input
              v-if="fila.f.doc && rutaMostrada?.id === fila.f.doc.id"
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
  margin: 4px 0 16px;
  padding: 20px 22px;
  background: var(--hoja);
  border: 1px solid var(--linea);
  border-radius: 2px;
  max-height: 60vh;
  overflow-y: auto;
}

.ayuda {
  margin: 6px 0 0;
  color: var(--gris);
  font-size: 0.8125rem;
}

/* Acciones */
.acciones {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
}
.acciones button {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.acciones svg {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.acciones .limite {
  margin: 0 0 0 auto;
}
.aviso-incorporado {
  margin: 12px 0 0;
  padding: 8px 12px;
  border-left: 3px solid var(--exito);
  font-size: 0.875rem;
}
.aviso-incorporado.repetido {
  border-left-color: var(--aviso);
  color: var(--aviso);
}
.fecha {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 4px;
  margin: 0 -4px;
  border: 0;
  border-radius: 3px;
  background: none;
  color: var(--tinta);
  font: inherit;
  cursor: pointer;
}
.fecha.sin,
.fecha.aproximada {
  color: var(--gris);
  font-style: italic;
}
.fecha svg {
  width: 11px;
  height: 11px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linejoin: round;
  opacity: 0;
  transition: opacity 0.12s;
}
.fecha:hover,
.fecha:focus-visible {
  background: var(--acento-flojo);
  color: var(--acento);
}
.fecha:hover svg,
.fecha:focus-visible svg,
.fecha.sin svg {
  opacity: 1;
}
.editar-fecha {
  padding: 1px 4px;
  border: 1px solid var(--acento);
  border-radius: 4px;
  background: var(--papel);
  color: var(--tinta);
  font: inherit;
}
.acciones button {
  padding: 8px 16px;
  border-radius: 6px;
  font-size: 0.875rem;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.acciones button:disabled {
  opacity: 0.45;
  cursor: default;
}
.incorporar {
  border: 0;
  background: var(--acento);
  color: var(--sobre-acento);
}
.escanear {
  border: 1px solid var(--linea);
  background: none;
  color: var(--tinta);
}
.escanear:hover:not(:disabled) {
  border-color: var(--acento);
  color: var(--acento);
}

/* Estado de las operaciones */
.error {
  margin: 12px 0 0;
  padding: 8px 12px;
  border-left: 3px solid var(--peligro);
  color: var(--peligro);
  font-size: 0.875rem;
}
.pendiente {
  margin: 12px 0 0;
  padding: 8px 12px;
  border-left: 3px solid var(--aviso);
  color: var(--aviso);
  font-size: 0.8125rem;
}
.escaneo {
  margin-top: 12px;
  font-size: 0.8125rem;
  color: var(--gris);
}
.escaneo p {
  margin: 0;
}
.escaneo ul {
  list-style: none;
  padding: 0;
  margin: 8px 0 0;
  font-size: 0.8125rem;
}
.escaneo ul {
  max-height: 140px;
  overflow-y: auto;
}
.escaneo li {
  display: flex;
  gap: 4px 10px;
  flex-wrap: wrap;
  padding: 2px 0;
}
.nombre {
  font-weight: 700;
  color: var(--tinta);
}
.estado {
  color: var(--gris);
}
li.rejected .estado,
li.failed .estado {
  color: var(--aviso);
}

/* Árbol de documentos */
.cabecera {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-top: 24px;
}
h2 {
  margin: 0;
  font: 600 1.125rem/1.3 var(--lectura);
}
.plegado {
  display: flex;
  gap: 12px;
}
.plegado button,
.copiar {
  padding: 0;
  background: none;
  border: 0;
  color: var(--gris);
  font-size: 0.75rem;
  cursor: pointer;
}
.plegado button:hover,
.copiar:hover {
  color: var(--acento);
}

/* La carpeta de origen, como raíz visible del árbol */
.origen {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 10px 0 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--acento-flojo);
}
.origen code {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  font: 600 0.8125rem/1.4 var(--codigo);
  color: var(--tinta);
}
.origen .ico-carpeta {
  flex: none;
}

.herramientas {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 10px 0 6px;
}
.contadores {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1 1 auto;
}
.contador {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border: 1px solid var(--linea);
  border-radius: 999px;
  background: var(--papel);
  color: var(--gris);
  font-size: 0.75rem;
  cursor: pointer;
}
.contador strong {
  color: var(--tinta);
}
.contador:hover,
.contador.activo {
  border-color: var(--acento);
}
.contador.activo {
  background: var(--acento-flojo);
}
.buscar {
  flex: 0 1 13rem;
  min-width: 8rem;
  padding: 5px 10px;
  border: 1px solid var(--linea);
  border-radius: 6px;
  background: var(--papel);
  font-size: 0.8125rem;
}
.vacio {
  margin-top: 12px;
}

/* Estados: un solo color por estado, el mismo en el punto y en el contador */
.est-indexado {
  --estado: var(--exito);
}
.est-pendiente {
  --estado: var(--aviso);
}
.est-ajeno {
  --estado: var(--linea);
}
.est-huerfano {
  --estado: var(--peligro);
}
.punto {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--estado, var(--gris));
}
.est-ajeno .punto {
  box-shadow: inset 0 0 0 1.5px var(--gris);
  background: none;
}

.arbol {
  list-style: none;
  margin: 4px 0 0;
  padding: 4px 0;
  font-size: 0.875rem;
}
.fila {
  --paso: 20px;
  display: flex;
  align-items: center;
  min-height: 30px;
  border-radius: 4px;
}
.fila:hover {
  background: var(--papel);
}
/* Líneas guía del árbol: vertical si el nivel sigue, codo en el último. */
.guia,
.rama {
  position: relative;
  flex: none;
  align-self: stretch;
  width: var(--paso);
}
.guia.sigue::before,
.rama::before {
  content: '';
  position: absolute;
  left: 9px;
  top: 0;
  bottom: 0;
  border-left: 1px solid var(--linea);
}
.rama.ultimo::before {
  bottom: 50%;
}
.rama::after {
  content: '';
  position: absolute;
  left: 9px;
  right: 3px;
  top: 50%;
  border-top: 1px solid var(--linea);
}
.fila:first-child > .rama::before {
  top: 50%;
}
.fila:first-child > .rama.ultimo::before {
  display: none;
}

.carpeta {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 2px 4px 2px 0;
  background: none;
  border: 0;
  color: var(--tinta);
  font-weight: 700;
  cursor: pointer;
}
.carpeta:hover .nombre-carpeta {
  color: var(--acento);
}
.ico-carpeta {
  width: 18px;
  height: 18px;
  fill: #e8b84a33;
  stroke: #c08a1e;
  stroke-width: 1.4;
  stroke-linejoin: round;
}
.ico-carpeta.abierta {
  fill: #e8b84a55;
}
.fila-carpeta .meta {
  margin-left: 10px;
}
.barra {
  flex: none;
  width: 48px;
  height: 4px;
  margin-left: 10px;
  border-radius: 2px;
  background: var(--linea);
  overflow: hidden;
}
.barra span {
  display: block;
  height: 100%;
  background: var(--exito);
}

/* Ficheros */
.tipo-fichero {
  flex: none;
  width: 34px;
  margin-right: 8px;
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
.ext-docx,
.ext-doc {
  background: #2b5fb8;
}
.ext-md,
.ext-txt {
  background: #4b5a6e;
}
.est-ajeno .tipo-fichero {
  background: none;
  box-shadow: inset 0 0 0 1px var(--linea);
  color: var(--gris);
}
.fila-fichero > .punto {
  margin-right: 8px;
}
.cuerpo {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 10px;
  min-width: 0;
  padding: 4px 0;
}
.nombre-fichero {
  overflow-wrap: anywhere;
  color: var(--tinta);
}
a.nombre-fichero {
  color: var(--acento);
  text-decoration: none;
}
a.nombre-fichero:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}
.est-ajeno .nombre-fichero,
.est-huerfano .nombre-fichero {
  color: var(--gris);
}
.est-huerfano .nombre-fichero {
  text-decoration: line-through;
}
.estado-texto {
  color: var(--estado);
  font-size: 0.75rem;
  font-weight: 700;
}
.est-ajeno .estado-texto {
  color: var(--gris);
  font-weight: 400;
}
.meta {
  color: var(--gris);
  font-weight: 400;
  font-size: 0.75rem;
  white-space: nowrap;
}
.etiqueta {
  padding: 0 6px;
  border-radius: 3px;
  background: var(--acento-flojo);
  color: var(--acento);
  font-size: 0.6875rem;
  font-weight: 700;
}
.etiqueta.aviso {
  background: none;
  box-shadow: inset 0 0 0 1px var(--aviso);
  color: var(--aviso);
}
/* Acciones discretas: aparecen al pasar por la fila o al llegar con teclado */
.acciones-fichero {
  display: inline-flex;
  gap: 10px;
  opacity: 0;
  transition: opacity 0.12s;
}
.fila:hover .acciones-fichero,
.fila:focus-within .acciones-fichero {
  opacity: 1;
}
@media (hover: none) {
  .acciones-fichero {
    opacity: 1;
  }
}
.via-app,
.quitar {
  padding: 0;
  background: none;
  border: 0;
  color: var(--gris);
  font-size: 0.75rem;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
}
.via-app:hover {
  color: var(--acento);
}
.quitar:hover {
  color: var(--peligro);
}
.copiada {
  color: var(--acento);
  font-size: 0.75rem;
}
.ruta {
  flex-basis: 100%;
  margin: 2px 0;
  padding: 5px 8px;
  border: 1px solid var(--acento);
  border-radius: 4px;
  background: var(--papel);
  font: 0.75rem/1.4 var(--codigo);
}
</style>
