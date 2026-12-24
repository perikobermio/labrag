<script setup>
/**
 * «Galdetu dokumentu hauei»: botón pequeño dentro de la caja de pregunta para
 * limitar las preguntas a uno o varios documentos.
 *
 * Por qué hace falta: nombrar el fichero en la pregunta ("en urriko orduen
 * bilera, ¿qué se propone?") no acota nada; la búsqueda lo toma como unas
 * palabras más y un documento enorme (el convenio) sigue llenando los
 * resultados. Elegido aquí, el servidor busca SOLO en esos documentos.
 *
 * Se pueden elegir documentos sueltos o carpetas enteras (Aktak,
 * Dokumentazioa…). Una carpeta se manda como carpeta, no como sus documentos:
 * el servidor la resuelve en cada pregunta, así que lo que se suba después a
 * ella también entra. Las carpetas aparecen plegadas; al buscar se abren.
 *
 * La selección se queda puesta entre preguntas (y entre recargas) hasta que
 * se quita: lo normal es hacer varias preguntas al mismo documento.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

// Documento: {id, title, path}. Carpeta: {folder, title}.
const seleccion = defineModel({ type: Array, default: () => [] })

const CLAVE = 'labrag.documentos.v1'
const abierto = ref(false)
const documentos = ref([])
const cargando = ref(false)
const error = ref(null)
const filtro = ref('')
const caja = ref(null)
const buscador = ref(null)

// Carpetas desplegadas en la lista. Por defecto, ninguna.
const abiertas = ref(new Set())

const elegidos = computed(() => new Set(seleccion.value.filter((d) => !d.folder).map((d) => d.id)))
const carpetasElegidas = computed(() => seleccion.value.filter((d) => d.folder).map((d) => d.folder))

const carpetaDe = (path) => (path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '')
const dentroDe = (carpeta, base) => carpeta === base || carpeta.startsWith(`${base}/`)
/** La carpeta elegida que cubre esta (ella misma o una de sus padres), o null. */
const cubiertaPor = (carpeta) => carpetasElegidas.value.find((c) => carpeta && dentroDe(carpeta, c)) || null

/** Agrupados por carpeta, con el filtro aplicado (título o ruta). */
const grupos = computed(() => {
  const f = filtro.value.trim().toLowerCase()
  const mapa = new Map()
  for (const d of documentos.value) {
    if (f && !`${d.title} ${d.path}`.toLowerCase().includes(f)) continue
    const carpeta = carpetaDe(d.path)
    if (!mapa.has(carpeta)) mapa.set(carpeta, [])
    mapa.get(carpeta).push(d)
  }
  return [...mapa.entries()].sort(([a], [b]) => a.localeCompare(b))
})

async function cargar() {
  cargando.value = true
  error.value = null
  try {
    const res = await fetch('documents')
    if (!res.ok) throw new Error(`${res.status}`)
    const datos = await res.json()
    documentos.value = datos.documents
      .filter((d) => !d.superseded && d.chunks > 0)
      .map((d) => ({ id: d.id, title: d.title, path: d.path }))
    // Un documento borrado, o una carpeta que ya no tiene nada, se cae de la
    // selección.
    const vivos = new Set(documentos.value.map((d) => d.id))
    const carpetas = documentos.value.map((d) => carpetaDe(d.path))
    const sigue = (d) =>
      d.folder ? carpetas.some((c) => dentroDe(c, d.folder)) : vivos.has(d.id)
    if (seleccion.value.some((d) => !sigue(d))) seleccion.value = seleccion.value.filter(sigue)
  } catch (e) {
    error.value = `Ezin izan dira dokumentuak kargatu (${e.message}).`
  } finally {
    cargando.value = false
  }
}

async function alternar() {
  abierto.value = !abierto.value
  if (abierto.value) {
    filtro.value = ''
    abiertas.value = new Set()
    cargar()
    await nextTick()
    buscador.value?.focus()
  }
}

function cambiar(doc) {
  seleccion.value = elegidos.value.has(doc.id)
    ? seleccion.value.filter((d) => d.id !== doc.id)
    : [...seleccion.value, doc]
}

function cambiarCarpeta(carpeta) {
  if (carpetasElegidas.value.includes(carpeta)) {
    seleccion.value = seleccion.value.filter((d) => d.folder !== carpeta)
    return
  }
  // Lo que ya quedaba dentro (documentos o subcarpetas) sobra: la carpeta lo cubre.
  seleccion.value = [
    ...seleccion.value.filter((d) =>
      d.folder ? !dentroDe(d.folder, carpeta) : !dentroDe(carpetaDe(d.path), carpeta),
    ),
    { folder: carpeta, title: `${carpeta}/` },
  ]
}

function plegar(carpeta) {
  const nuevas = new Set(abiertas.value)
  nuevas.has(carpeta) ? nuevas.delete(carpeta) : nuevas.add(carpeta)
  abiertas.value = nuevas
}
const estaAbierta = (carpeta) => !!filtro.value.trim() || abiertas.value.has(carpeta)

function quitar(id) {
  seleccion.value = seleccion.value.filter((d) => d.id !== id)
}

function cerrarFuera(evento) {
  if (abierto.value && caja.value && !caja.value.contains(evento.target)) abierto.value = false
}
function teclas(evento) {
  if (evento.key === 'Escape' && abierto.value) {
    abierto.value = false
    evento.stopPropagation()
  }
}

onMounted(() => {
  try {
    const guardada = JSON.parse(localStorage.getItem(CLAVE) || '[]')
    if (Array.isArray(guardada) && guardada.length) {
      seleccion.value = guardada
      cargar() // para descartar los que se hayan borrado mientras tanto
    }
  } catch {
    localStorage.removeItem(CLAVE)
  }
  document.addEventListener('pointerdown', cerrarFuera)
})
onBeforeUnmount(() => document.removeEventListener('pointerdown', cerrarFuera))

watch(seleccion, (s) => {
  try {
    localStorage.setItem(CLAVE, JSON.stringify(s))
  } catch {
    /* sin almacenamiento: la selección vive solo en memoria */
  }
})

defineExpose({ quitar })
</script>

<template>
  <div ref="caja" class="selector" @keydown="teclas">
    <button
      type="button"
      class="disparador"
      :class="{ activo: seleccion.length }"
      :aria-expanded="abierto"
      aria-haspopup="dialog"
      :title="seleccion.length ? `${seleccion.length} dokumenturi galdetzen` : 'Dokumentu jakin bati galdetu'"
      @click="alternar"
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M7 3h7l5 5v13H7z" />
        <path d="M14 3v5h5" />
      </svg>
      <span v-if="seleccion.length" class="cuenta">{{ seleccion.length }}</span>
      <span class="oculto">Dokumentu jakin bati galdetu</span>
    </button>

    <div v-if="abierto" class="flotante" role="dialog" aria-label="Galdetzeko dokumentuak">
      <header>
        <strong>Galdetu dokumentu hauei</strong>
        <button v-if="seleccion.length" type="button" class="enlace" @click="seleccion = []">
          Guztiak kendu
        </button>
      </header>
      <input
        ref="buscador"
        v-model="filtro"
        type="search"
        class="buscador"
        placeholder="Bilatu izenez edo karpetaz…"
        aria-label="Dokumentuak iragazi"
      />
      <p v-if="cargando && !documentos.length" class="nota">Kargatzen…</p>
      <p v-else-if="error" class="nota error">{{ error }}</p>
      <p v-else-if="!grupos.length" class="nota">Ez dago bat datorren dokumenturik.</p>
      <div v-else class="lista">
        <section v-for="[carpeta, docs] in grupos" :key="carpeta">
          <div class="carpeta">
            <button
              type="button"
              class="plegar"
              :aria-expanded="estaAbierta(carpeta)"
              :aria-label="`${carpeta || 'Karpeta nagusia'} ${estaAbierta(carpeta) ? 'tolestu' : 'zabaldu'}`"
              @click="plegar(carpeta)"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
            </button>
            <label v-if="carpeta" :title="`${carpeta} karpeta osoari galdetu (gero gehitzen dena ere bai)`">
              <input
                type="checkbox"
                :checked="!!cubiertaPor(carpeta)"
                :disabled="!!cubiertaPor(carpeta) && cubiertaPor(carpeta) !== carpeta"
                @change="cambiarCarpeta(carpeta)"
              />
              <span class="nombre">{{ carpeta }}</span>
            </label>
            <span v-else class="nombre" @click="plegar(carpeta)">Karpeta nagusia</span>
            <span class="num">{{ docs.length }}</span>
          </div>
          <template v-if="estaAbierta(carpeta)">
            <label v-for="d in docs" :key="d.id" class="doc" :title="d.path">
              <input
                type="checkbox"
                :checked="!!cubiertaPor(carpeta) || elegidos.has(d.id)"
                :disabled="!!cubiertaPor(carpeta)"
                @change="cambiar(d)"
              />
              <span>{{ d.title }}</span>
            </label>
          </template>
        </section>
      </div>
      <p class="nota pie">
        <template v-if="seleccion.length">
          Galderek hautatutako
          <template v-if="carpetasElegidas.length">karpeta eta </template>dokumentuetan
          bakarrik bilatuko dute.
        </template>
        <template v-else>Ezer hautatu gabe, dokumentu guztietan bilatzen da.</template>
      </p>
    </div>
  </div>
</template>

<style scoped>
.selector {
  position: absolute;
  top: 50%;
  left: 6px;
  transform: translateY(-50%);
  display: flex;
}
.disparador {
  position: relative;
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--gris);
  cursor: pointer;
}
.disparador:hover,
.disparador[aria-expanded='true'] {
  background: var(--papel);
  color: var(--tinta);
}
.disparador.activo {
  color: var(--acento);
}
.disparador svg {
  width: 17px;
  height: 17px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linejoin: round;
}
.cuenta {
  position: absolute;
  top: 1px;
  right: 0;
  min-width: 13px;
  height: 13px;
  padding: 0 3px;
  border-radius: 7px;
  background: var(--acento);
  color: var(--sobre-acento);
  font: 700 0.5625rem/13px var(--interfaz);
  text-align: center;
}

.flotante {
  position: absolute;
  bottom: calc(100% + 12px);
  left: -6px;
  z-index: 20;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: min(380px, calc(100vw - 40px));
  max-height: min(420px, 60vh);
  padding: 12px;
  border: 1px solid var(--linea);
  border-radius: 10px;
  background: var(--hoja);
  box-shadow: 0 12px 36px rgb(0 0 0 / 0.22);
}
.flotante header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.875rem;
}
.buscador {
  padding: 6px 10px;
  border: 1px solid var(--linea);
  border-radius: 6px;
  background: var(--papel);
  color: var(--tinta);
  font: inherit;
  font-size: 0.8125rem;
}
.buscador:focus {
  outline: 2px solid var(--acento);
  outline-offset: -1px;
}
.lista {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}
.carpeta {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
  padding: 2px 4px 2px 0;
  border-radius: 5px;
  color: var(--gris);
  font-size: 0.6875rem;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}
.carpeta:hover {
  background: var(--papel);
}
.carpeta label {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 8px;
  min-width: 0;
  cursor: pointer;
}
.carpeta .nombre {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}
.carpeta input {
  margin: 0;
  accent-color: var(--acento);
}
.carpeta .num {
  font-weight: 400;
  letter-spacing: 0;
}
.plegar {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: none;
  color: inherit;
  cursor: pointer;
}
.plegar svg {
  width: 13px;
  height: 13px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2.2;
  transition: transform 0.12s;
}
.plegar[aria-expanded='true'] svg {
  transform: rotate(90deg);
}
.doc {
  display: flex;
  margin-left: 24px;
  align-items: flex-start;
  gap: 8px;
  padding: 4px 6px;
  border-radius: 5px;
  font-size: 0.8125rem;
  cursor: pointer;
}
.doc:hover {
  background: var(--papel);
}
.doc input {
  margin-top: 2px;
  accent-color: var(--acento);
}
.nota {
  margin: 0;
  color: var(--gris);
  font-size: 0.75rem;
}
.nota.error {
  color: var(--peligro);
}
.pie {
  padding-top: 6px;
  border-top: 1px solid var(--linea);
}
.enlace {
  padding: 0;
  border: 0;
  background: none;
  color: var(--acento);
  font: inherit;
  font-size: 0.75rem;
  text-decoration: underline;
  cursor: pointer;
}
.oculto {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
</style>
