<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import DocumentosPanel from './DocumentosPanel.vue'
import DocumentosSelector from './DocumentosSelector.vue'

// La conversacion vive en el navegador y se persiste en localStorage: un F5 no
// debe perderla ni volver a preguntar al proveedor.
const turnos = ref([])
const pregunta = ref('')
const cargando = ref(false)
const salud = ref(null)
// ?docs en la URL abre el panel de documentos, para poder enlazarlo.
const panelAbierto = ref(false)
// Ruta que se está mostrando para copiar: {id, ruta, copiada}.
const rutaMostrada = ref(null)
const entrada = ref(null)
const hilo = ref(null)

// Turnos que se mandan al servidor. Él aplica además su propio tope de tokens.
const MAX_HISTORIAL = 10

// La conversación se guarda en el navegador, no en el servidor: es de quien la
// tiene delante, sobrevive a un F5 y no crea sesiones que caducar. Se conservan
// los últimos MAX_HISTORIAL pares, que es justo el contexto que se envía.
const CLAVE_GUARDADO = 'labrag.conversacion.v1'

function guardar() {
  try {
    // Los turnos a medias no se guardan: al restaurar quedaría un cursor
    // parpadeando para siempre.
    const limpios = turnos.value
      .filter((t) => !t.generando)
      .slice(-MAX_HISTORIAL * 2)
    localStorage.setItem(CLAVE_GUARDADO, JSON.stringify(limpios))
  } catch {
    // Ventana privada, cuota llena o almacenamiento bloqueado: no pasa nada,
    // la conversación sigue viva en memoria.
  }
}

function restaurar() {
  try {
    const crudo = localStorage.getItem(CLAVE_GUARDADO)
    if (!crudo) return
    const guardados = JSON.parse(crudo)
    if (!Array.isArray(guardados)) return
    turnos.value = guardados.map((t) => ({
      ...t,
      generando: false,
      abierto: {},
      // Al restaurar, los fragmentos vuelven ocultos: con respuesta redactada
      // son el respaldo, no el contenido. Sin respuesta (modo búsqueda) los
      // fragmentos SON la respuesta y se siguen viendo.
      verFragmentos: !t.answer,
      id: siguienteId(),
    }))
  } catch {
    localStorage.removeItem(CLAVE_GUARDADO)
  }
}

// Documentos a los que se limita la pregunta (botón de la caja de pregunta).
const documentosElegidos = ref([])

const url = new URLSearchParams(location.search)
// Selector oculto para comparar recuperadores a mano: ?retriever=lexical
const retriever = url.get('retriever') || null
const docType = url.get('doc_type') || null

const puedeEnviar = computed(() => pregunta.value.trim() && !cargando.value)
const conLlm = computed(() => salud.value?.llm?.enabled === true)
const conVectores = computed(() => salud.value?.embeddings?.enabled === true)

// Se persiste en cada cambio: es barato y evita perder la conversación si el
// navegador se cierra de golpe.
watch(turnos, guardar, { deep: true })

async function refrescarSalud() {
  try {
    salud.value = await (await fetch('health')).json()
  } catch {
    salud.value = { status: 'error' }
  }
}

onMounted(async () => {
  restaurar()
  await refrescarSalud()
  // Sin documentos no hay nada que consultar: se abre el panel de subida.
  if (url.has('docs') || salud.value?.documents === 0) panelAbierto.value = true
  // ?q=... rellena el cuadro pero NO se envía: recargar la página no debe
  // gastar una consulta del proveedor. El envío lo decide la persona.
  const inicial = url.get('q')
  if (inicial && !turnos.value.length) pregunta.value = inicial
  entrada.value?.focus()
})

async function alFondo() {
  await nextTick()
  hilo.value?.scrollTo({ top: hilo.value.scrollHeight, behavior: 'smooth' })
}

async function preguntar() {
  const q = pregunta.value.trim()
  if (!q || cargando.value) return
  pregunta.value = ''
  // El historial se calcula ANTES de apilar el turno nuevo: si no, la pregunta
  // actual entraría en su propio contexto.
  const contexto = historial()
  const acotada = documentosElegidos.value.map(({ id, folder, title }) => ({ id, folder, title }))
  turnos.value.push({ rol: 'usuario', texto: q, documentos: acotada })
  cargando.value = true
  // La URL refleja la ultima consulta, para poder compartirla.
  history.replaceState(null, '', `?${new URLSearchParams({ q })}`)
  alFondo()

  // No se manda k: lo decide el servidor (LLM_TOP_K), que es quien conoce el
  // límite de tokens por minuto del proveedor.
  const params = new URLSearchParams({ q })
  if (retriever) params.set('retriever', retriever)
  if (docType) params.set('doc_type', docType)
  // Las carpetas van como carpetas: el servidor las resuelve al preguntar.
  for (const d of acotada) d.folder ? params.append('folders', d.folder) : params.append('documents', d.id)

  try {
    if (conLlm.value) await preguntarConLlm(params, contexto)
    else await buscarSinLlm(params)
  } catch (e) {
    turnos.value.push({ rol: 'error', texto: e.message })
  } finally {
    cargando.value = false
    alFondo()
    entrada.value?.focus()
  }
}

/** Modo búsqueda: sin LLM, solo fragmentos. */
async function buscarSinLlm(params) {
  const res = await fetch(`search?${params}`)
  if (!res.ok) throw new Error(`bilaketak ${res.status} itzuli du`)
  const datos = await res.json()
  // Sin LLM los fragmentos SON la respuesta: aquí se muestran.
  turnos.value.push({
    rol: 'sistema', ...datos, abierto: {}, verFragmentos: true, id: siguienteId(),
  })
}

/**
 * Modo RAG: /ask por SSE. Los fragmentos llegan en el primer evento, así que
 * las citas se pintan antes de que el modelo termine de escribir — en un
 * modelo local sobre CPU esa diferencia se nota.
 */
/**
 * Pares pregunta/respuesta de los turnos anteriores, del más antiguo al más
 * reciente. El servidor no guarda sesiones: el historial lo manda el cliente,
 * así que dos pestañas no se pisan la conversación. El recorte final (turnos y
 * tokens) lo hace el servidor, que es quien conoce el límite del proveedor.
 */
function historial() {
  const pares = []
  for (let i = 0; i < turnos.value.length; i++) {
    const t = turnos.value[i]
    if (t.rol !== 'usuario') continue
    const respuesta = turnos.value[i + 1]
    if (respuesta?.rol === 'sistema' && respuesta.answer) {
      pares.push({
        q: t.texto,
        a: respuesta.answer,
        // Documentos en los que se basó: si la siguiente pregunta solo habla de
        // esta respuesta ("resúmemelo"), el servidor busca dentro de ellos.
        // Se prefieren los CITADOS: son los que el modelo usó de verdad. Los
        // recuperados incluyen documentos que no aportaron nada, y acotar con
        // ellos no acota nada.
        docs: [
          ...new Set(
            (respuesta.citations?.length
              ? respuesta.citations
              : respuesta.chunks || []
            ).map((c) => c.document_id),
          ),
        ],
      })
    }
  }
  return pares.slice(-MAX_HISTORIAL)
}

async function preguntarConLlm(params, contexto) {
  const res = await fetch(`ask?${params}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ history: contexto }),
  })
  if (!res.ok) {
    const detalle = await res.json().catch(() => ({}))
    throw new Error(detalle.detail || `kontsultak ${res.status} itzuli du`)
  }

  turnos.value.push({
    rol: 'sistema',
    answer: '',
    chunks: [],
    citations: [],
    invalid_markers: [],
    generando: true,
    abierto: {},
    // Con respuesta redactada los fragmentos son el respaldo, no el contenido:
    // se ocultan y se despliegan a voluntad.
    verFragmentos: false,
    id: siguienteId(),
  })
  // Hay que mutar el proxy reactivo que devuelve el array, NO el objeto
  // literal que se acaba de insertar: mutar el original no repinta nada.
  const turno = turnos.value[turnos.value.length - 1]
  cargando.value = false  // desde aquí el indicador es el propio texto

  const lector = res.body.getReader()
  const decodificador = new TextDecoder()
  let pendiente = ''

  try {
    while (true) {
      const { done, value } = await lector.read()
      if (done) break
      pendiente += decodificador.decode(value, { stream: true })
      // Un evento SSE termina en línea en blanco; lo que quede se guarda.
      const bloques = pendiente.split('\n\n')
      pendiente = bloques.pop()
      for (const bloque of bloques) aplicarEvento(turno, bloque)
    }
  } catch (e) {
    // La conexión se cortó a mitad ("Error in input stream", "network error"):
    // se conserva lo ya escrito y se explica en vez de mostrar el error crudo.
    console.error('erantzuna moztu da', e)
    turno.error = 'Zerbitzariarekiko konexioa eten egin da erantzuna idazten ari zela. Saiatu berriro.'
  }
  // Sin `done` ni `error` la respuesta quedó incompleta aunque no saltara nada.
  if (turno.generando && !turno.error) {
    turno.error = 'Erantzuna osatu gabe geratu da. Saiatu berriro.'
  }
  turno.generando = false
}

function aplicarEvento(turno, bloque) {
  let evento = 'message'
  let crudo = ''
  for (const linea of bloque.split('\n')) {
    if (linea.startsWith('event: ')) evento = linea.slice(7).trim()
    else if (linea.startsWith('data: ')) crudo += linea.slice(6)
  }
  if (!crudo) return
  const datos = JSON.parse(crudo)

  if (evento === 'chunks') turno.chunks = datos.chunks
  else if (evento === 'provider') turno.llm = { ...(turno.llm || {}), ...datos }
  else if (evento === 'delta') {
    turno.answer += datos.text
    alFondo()
  } else if (evento === 'done') Object.assign(turno, datos, { generando: false })
  else if (evento === 'error') {
    turno.generando = false
    turno.error = datos.detail
  }
}

/**
 * Parte el texto por los marcadores ** — los del resaltado del servidor y los
 * de negrita que escribe la LLM, que son el mismo carácter. Sin v-html.
 */
function tramos(texto) {
  const partes = (texto || '').split('**')
  // Marcador impar (una LLM puede dejarse uno sin cerrar): se une el último
  // trozo al anterior en lugar de poner en negrita todo el final.
  if (partes.length % 2 === 0) partes[partes.length - 2] += partes.pop()
  return partes.map((t, i) => ({ t, resaltado: i % 2 === 1 }))
}

/**
 * Trocea la respuesta en texto, negritas y citas. Las citas son pinchables
 * porque los fragmentos están ocultos por defecto: sin esto, un [3] no
 * llevaría a ninguna parte.
 */
function piezas(texto) {
  const salida = []
  for (const tramo of tramos(texto)) {
    if (tramo.resaltado) {
      salida.push({ tipo: 'negrita', texto: tramo.t })
      continue
    }
    let ultimo = 0
    for (const m of tramo.t.matchAll(/\[(\d{1,2})\]/g)) {
      if (m.index > ultimo) salida.push({ tipo: 'texto', texto: tramo.t.slice(ultimo, m.index) })
      salida.push({ tipo: 'cita', texto: m[0], n: Number(m[1]) })
      ultimo = m.index + m[0].length
    }
    if (ultimo < tramo.t.length) salida.push({ tipo: 'texto', texto: tramo.t.slice(ultimo) })
  }
  return salida
}

/** Despliega los fragmentos y lleva al que corresponde a la cita. */
async function irACita(turno, n) {
  turno.verFragmentos = true
  await nextTick()
  const destino = document.getElementById(`frag-${turno.id}-${n}`)
  if (!destino) return
  destino.scrollIntoView({ behavior: 'smooth', block: 'center' })
  destino.classList.add('destacado')
  setTimeout(() => destino.classList.remove('destacado'), 1600)
}

const formato = new Intl.NumberFormat('de-DE')

let contador = 0
const siguienteId = () => ++contador

/**
 * Enlace del documento, por orden de preferencia:
 *  1. source_url — una URL pública de verdad (DOCS_BASE_URL), si está definida
 *  2. file_url — la ruta natural en disco, si DOCS_LINK_MODE=file
 *  3. la API, que sirve el fichero y siempre abre
 * El ancla #page=N la respetan los visores de PDF del navegador.
 */
function enlaceDocumento(chunk) {
  const base =
    chunk.source_url ||
    (esRutaLocal(chunk) ? chunk.file_url : null) ||
    `documents/${chunk.document_id}/original`
  const ancla = chunk.paginated && chunk.page_from ? `#page=${chunk.page_from}` : ''
  return `${base}${ancla}`
}

function enlaceViaApp(chunk) {
  const ancla = chunk.paginated && chunk.page_from ? `#page=${chunk.page_from}` : ''
  return `documents/${chunk.document_id}/original${ancla}`
}

function esRutaLocal(chunk) {
  return !chunk.source_url && salud.value?.link_mode === 'file' && !!chunk.file_url
}

/**
 * Los navegadores BLOQUEAN abrir file:// desde una página http ("Not allowed to
 * load local resource"), así que pulsar la ruta natural no puede abrir nada.
 * Lo que se hace es MOSTRARLA, seleccionada y lista para copiar, e intentar
 * además el portapapeles. Se muestra siempre y no solo cuando el portapapeles
 * falla: si el navegador lo deniega —headless, permisos, contexto no seguro—
 * un clic que no produce nada visible es peor que no tener la función.
 * El enlace «abrir» de al lado sí abre el documento, servido por la API.
 */
async function mostrarRuta(chunk) {
  const ruta = chunk.local_path || chunk.file_url
  rutaMostrada.value = { id: chunk.chunk_id, ruta, copiada: false }
  try {
    await navigator.clipboard.writeText(ruta)
    if (rutaMostrada.value?.id === chunk.chunk_id) rutaMostrada.value.copiada = true
  } catch {
    // Se queda visible para copiarla a mano.
  }
}

function alternar(turno, id) {
  turno.abierto[id] = !turno.abierto[id]
}

function limpiar() {
  turnos.value = []
  pregunta.value = ''
  try {
    localStorage.removeItem(CLAVE_GUARDADO)
  } catch {
    // ignorable: si no se puede escribir, tampoco había nada guardado
  }
  // Tambien se quita ?q= de la URL: si no, recargar volveria a lanzar la
  // busqueda que acabamos de limpiar.
  history.replaceState(null, '', location.pathname)
  entrada.value?.focus()
}
</script>

<template>
  <div class="marco">
    <header>
      <div class="titulo">
        <h1>Dokumentu-kontsulta</h1>
        <nav>
          <!-- Iconos con title y aria-label: un icono solo no dice qué hace. -->
          <button
            v-if="turnos.length"
            class="icono"
            title="Elkarrizketa garbitu"
            aria-label="Elkarrizketa garbitu"
            @click="limpiar"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M4 6h12M8 6V4.5A1 1 0 0 1 9 3.5h2a1 1 0 0 1 1 1V6" />
              <path d="M5.5 6l.7 9a1 1 0 0 0 1 1h5.6a1 1 0 0 0 1-1l.7-9" />
              <path d="M8.5 9v4.5M11.5 9v4.5" />
            </svg>
          </button>
          <button
            class="documentos"
            :class="{ activo: panelAbierto }"
            :aria-pressed="panelAbierto"
            @click="panelAbierto = !panelAbierto"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M2.5 5.5a1 1 0 0 1 1-1h3.2l1.5 2h7.3a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1z" />
            </svg>
            {{ panelAbierto ? 'Dokumentuak ezkutatu' : 'Dokumentuak' }}
          </button>
        </nav>
      </div>
      <p class="estado" v-if="salud">
        <template v-if="salud.status === 'ok'">
          Dokumentuak: {{ formato.format(salud.documents) }} ·
          zatiak: {{ formato.format(salud.chunks) }}.
          <template v-if="conVectores">Esanahiaren arabera bilatzen du</template>
          <template v-else>Hitzen arabera bilatzen du</template><template v-if="conLlm">
            eta {{ salud.llm.model }} ereduarekin idazten du</template>.
        </template>
        <template v-else>
          <span class="sin-conexion">Ez dago zerbitzariarekin konexiorik.</span>
        </template>
      </p>
    </header>

    <DocumentosPanel v-if="panelAbierto" :salud="salud" @cambio="refrescarSalud" />

    <main class="hilo" ref="hilo">
      <div class="vacio" v-if="!turnos.length">
        <p class="invitacion">Zer jakin nahi duzu dokumentazioari buruz?</p>
        <p v-if="conLlm" class="explicacion">
          Galdetu zure hitzekin, euskaraz edo gaztelaniaz. Erantzuna dokumentuek
          diotenarekin bakarrik idazten da, eta baieztapen bakoitzak bere aipua du:
          sakatu paragrafo zehatza ikusteko eta jatorrizkoa irekitzeko.
        </p>
        <p v-else class="explicacion">
          Galdetu zure hitzekin. Oraingoz bilaketa testuala da: zure hitzak dituzten
          zatiak ikusiko dituzu, bakoitza bere dokumentu eta orrialdearekin.
        </p>
      </div>

      <template v-for="(turno, i) in turnos" :key="i">
        <template v-if="turno.rol === 'usuario'">
          <h2 class="pregunta">{{ turno.texto }}</h2>
          <p v-if="turno.documentos?.length" class="acotada">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3h7l5 5v13H7z" /><path d="M14 3v5h5" /></svg>
            {{ turno.documentos.map((d) => d.title).join(' · ') }}
          </p>
        </template>

        <p v-else-if="turno.rol === 'error'" class="error">{{ turno.texto }}</p>

        <section v-else class="respuesta">
          <div class="cuerpo">
            <p v-if="turno.answer" class="redactada">
              <template v-for="(pieza, j) in piezas(turno.answer)" :key="j">
                <strong v-if="pieza.tipo === 'negrita'">{{ pieza.texto }}</strong>
                <button
                  v-else-if="pieza.tipo === 'cita'"
                  class="cita-marca"
                  :title="`${pieza.n}. zatia ikusi`"
                  :aria-label="`${pieza.n}. zatia ikusi`"
                  @click="irACita(turno, pieza.n)"
                >{{ pieza.n }}</button>
                <template v-else>{{ pieza.texto }}</template>
              </template>
              <span v-if="turno.generando" class="cursor" aria-hidden="true"></span>
            </p>
            <p v-else-if="turno.generando" class="pensando">Zatiak irakurtzen…</p>

            <p v-if="turno.error" class="error">{{ turno.error }}</p>

            <p v-if="turno.llm?.stop_reason === 'length'" class="alarma">
              Erantzuna moztu egin da luzera-mugara iristean. Egin galdera
              zehatzagoa edo igo LLM_MAX_TOKENS.
            </p>

            <p v-if="turno.invalid_markers?.length" class="alarma">
              Erantzunak
              {{ turno.invalid_markers.map((n) => `[${n}]`).join(', ') }} aipatzen du,
              baina ez dator bat berreskuratutako inongo zatirekin. Egiaztatu
              jatorrizkoa ontzat eman aurretik.
            </p>
          </div>

          <div class="pie">
            <p v-if="!turno.chunks.length && !turno.generando" class="sin-resultados">
              <template v-if="conVectores">
                Indexatutako dokumentuek ez dute galdera honekin zerikusirik duen
                ezer. Saiatu beste modu batera galdetzen, edo egiaztatu
                Dokumentuak atalean bilatzen duzuna gehituta dagoela.
              </template>
              <template v-else>
                Ez dago hitz horiek dituen zatirik. Erabili dokumentuaren beraren
                hitzak (adibidez «txanda», eta ez «ordutegia»): bilaketa honek ez
                ditu oraindik sinonimoak ulertzen.
              </template>
            </p>

            <template v-else-if="turno.chunks.length">
              <p v-if="turno.search_query" class="contexto">
                Jarraipen-galdera: «{{ turno.search_query }}» bilatu da,
                elkarrizketa kontuan hartuta.
              </p>

              <p v-if="turno.llm?.model" class="firma">
                Idazlea: {{ turno.llm.model }}<template v-if="turno.llm.provider">
                  ({{ turno.llm.provider }})</template><template v-if="turno.cached">,
                  cachetik berreskuratua</template>.
              </p>

              <button
                v-if="turno.answer"
                class="alternable"
                :aria-expanded="turno.verFragmentos"
                @click="turno.verFragmentos = !turno.verFragmentos"
              >
                <svg class="flecha" :class="{ girada: turno.verFragmentos }" viewBox="0 0 10 10" aria-hidden="true">
                  <path d="M3 1.5 6.5 5 3 8.5" />
                </svg>
                Kontsultatutako zatiak ({{ turno.chunks.length }})
                {{ turno.verFragmentos ? 'ezkutatu' : 'ikusi' }}
              </button>
              <p v-else class="recuento">
                Aurkitutako zatiak: {{ turno.chunks.length }}
              </p>

              <ol v-show="turno.verFragmentos" class="fragmentos">
                <li
                  v-for="(chunk, n) in turno.chunks"
                  :id="`frag-${turno.id}-${n + 1}`"
                  :key="chunk.chunk_id"
                  class="fragmento"
                >
                  <span class="numero" aria-hidden="true">{{ n + 1 }}</span>
                  <p class="cita">
                    <a
                      :href="enlaceDocumento(chunk)"
                      :title="chunk.local_path || ''"
                      target="_blank"
                      @click="esRutaLocal(chunk) && ($event.preventDefault(), mostrarRuta(chunk))"
                      >{{ chunk.citation }}</a
                    >
                    <a
                      v-if="esRutaLocal(chunk)"
                      class="via-app"
                      :href="enlaceViaApp(chunk)"
                      target="_blank"
                      title="Nabigatzailean ireki, aplikazioak zerbitzatuta"
                      >Nabigatzailean ireki</a
                    >
                    <span v-if="rutaMostrada?.id === chunk.chunk_id" class="copiada">{{
                      rutaMostrada.copiada ? 'Bidea kopiatuta' : 'Kopiatu bidea:'
                    }}</span>
                    <span v-if="chunk.matched_by === 'trigram'" class="aproximado"
                      >Gutxi gorabeherako bat-etortzea</span
                    >
                  </p>

                  <input
                    v-if="rutaMostrada?.id === chunk.chunk_id"
                    class="ruta"
                    readonly
                    :value="rutaMostrada.ruta"
                    @focus="$event.target.select()"
                  />

                  <p class="texto">
                    <template v-for="(tramo, j) in tramos(chunk.snippet)" :key="j">
                      <strong v-if="tramo.resaltado" class="match">{{ tramo.t }}</strong>
                      <template v-else>{{ tramo.t }}</template>
                    </template>
                  </p>

                  <button
                    class="mas"
                    :aria-expanded="!!turno.abierto[chunk.chunk_id]"
                    @click="alternar(turno, chunk.chunk_id)"
                  >
                    {{ turno.abierto[chunk.chunk_id] ? 'Zati osoa ezkutatu' : 'Zati osoa ikusi' }}
                  </button>
                  <pre v-if="turno.abierto[chunk.chunk_id]" class="completo">{{ chunk.content }}</pre>
                </li>
              </ol>
            </template>
          </div>
        </section>
      </template>

      <p v-if="cargando" class="pensando">Dokumentuetan bilatzen…</p>
    </main>

    <form class="entrada" @submit.prevent="preguntar">
      <ul v-if="documentosElegidos.length" class="elegidos" aria-label="Galdetzen zaien dokumentuak">
        <li
          v-for="d in documentosElegidos"
          :key="d.folder ? `karpeta:${d.folder}` : d.id"
          :class="{ carpeta: d.folder }"
          :title="d.folder ? `${d.folder} karpeta osoa` : d.path"
        >
          <svg v-if="d.folder" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2h8.8A1.5 1.5 0 0 1 21 9.5v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" />
          </svg>
          <span>{{ d.title }}</span>
          <button
            type="button"
            :aria-label="`${d.title} kendu`"
            @click="documentosElegidos = documentosElegidos.filter((x) => x !== d)"
          >✕</button>
        </li>
      </ul>
      <label class="oculto" for="pregunta">Zure galdera</label>
      <div class="campo-pregunta">
        <DocumentosSelector v-model="documentosElegidos" />
        <input
          id="pregunta"
          ref="entrada"
          v-model="pregunta"
          type="text"
          :placeholder="documentosElegidos.length
            ? 'Galdetu hautatutako dokumentuei…'
            : 'Zenbat aurrerapenez jakinarazi behar didate txanda-aldaketa bat?'"
          autocomplete="off"
        />
      </div>
      <button type="submit" :disabled="!puedeEnviar">
        {{ conLlm ? 'Galdetu' : 'Bilatu' }}
      </button>
    </form>
  </div>
</template>

<style scoped>
.marco {
  --ancho-texto: 40rem;
  max-width: 64rem;
  margin: 0 auto;
  height: 100vh;
  height: 100dvh;
  display: flex;
  flex-direction: column;
  padding: 0 clamp(16px, 4vw, 40px);
}

/* Cabecera */
header {
  padding: 22px 0 14px;
}
.titulo {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
h1 {
  margin: 0;
  font: 600 1.5rem/1.2 var(--lectura);
  letter-spacing: -0.01em;
}
nav {
  display: flex;
  gap: 4px;
  flex-shrink: 0;
}
.icono,
.documentos {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  background: none;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 6px;
  cursor: pointer;
  color: var(--gris);
  font-size: 0.875rem;
}
.documentos {
  padding: 6px 11px 6px 9px;
  border-color: var(--linea);
  color: var(--tinta);
}
.icono svg,
.documentos svg {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.icono:hover,
.documentos:hover {
  color: var(--acento);
  border-color: var(--acento);
}
.documentos.activo {
  background: var(--acento-flojo);
  border-color: var(--acento);
  color: var(--acento);
}
.estado {
  margin: 4px 0 0;
  font-size: 0.875rem;
  color: var(--gris);
}
.sin-conexion {
  color: var(--peligro);
}

/* Hilo */
.hilo {
  flex: 1;
  overflow-y: auto;
  padding: 8px 0 32px;
  border-top: 1px solid var(--linea);
  scroll-padding-top: 16px;
}

.vacio {
  max-width: var(--ancho-texto);
  padding-top: clamp(32px, 12vh, 120px);
}
.invitacion {
  margin: 0 0 12px;
  font: 500 clamp(1.75rem, 4vw, 2.5rem)/1.15 var(--lectura);
  letter-spacing: -0.015em;
  text-wrap: balance;
}
.explicacion {
  margin: 0;
  max-width: 34rem;
  color: var(--gris);
}

/* La pregunta hace de titular de su respuesta. */
.pregunta {
  margin: 36px 0 14px;
  max-width: var(--ancho-texto);
  font: 700 1.1875rem/1.35 var(--interfaz);
  text-wrap: balance;
}
.pregunta:first-of-type {
  margin-top: 24px;
}

.respuesta {
  display: grid;
  grid-template-columns: minmax(0, var(--ancho-texto));
  padding-bottom: 8px;
}

.redactada {
  margin: 0 0 14px;
  white-space: pre-wrap;
  font: 1.0625rem/1.7 var(--lectura);
  font-optical-sizing: auto;
}
.redactada strong {
  font-weight: 650;
}
.cita-marca {
  display: inline-block;
  min-width: 1.35em;
  margin: 0 1px;
  padding: 0 4px;
  vertical-align: 0.35em;
  border: 0;
  border-radius: 3px;
  background: var(--acento-flojo);
  color: var(--acento);
  font: 700 0.6875rem/1.5 var(--interfaz);
  text-align: center;
  cursor: pointer;
}
.cita-marca:hover {
  background: var(--acento);
  color: var(--sobre-acento);
}
.cursor {
  display: inline-block;
  width: 0.5em;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -0.15em;
  background: var(--acento);
  animation: parpadeo 1s steps(2) infinite;
}
@keyframes parpadeo {
  to { opacity: 0; }
}
.pensando {
  margin: 0 0 14px;
  color: var(--gris);
  font-style: italic;
  font-family: var(--lectura);
}

/* Avisos */
.alarma {
  margin: 0 0 14px;
  padding: 10px 14px;
  border-left: 3px solid var(--aviso);
  background: var(--hoja);
  color: var(--aviso);
  font-size: 0.875rem;
}
.error {
  max-width: var(--ancho-texto);
  margin: 0 0 14px;
  padding: 10px 14px;
  border-left: 3px solid var(--peligro);
  background: var(--hoja);
  color: var(--peligro);
  font-size: 0.9375rem;
}
.sin-resultados {
  max-width: var(--ancho-texto);
  margin: 0;
  color: var(--gris);
}
.contexto,
.firma {
  margin: 0 0 6px;
  font-size: 0.8125rem;
  color: var(--gris);
}
.contexto {
  font-style: italic;
}

.alternable {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 4px 0 0;
  padding: 4px 0;
  background: none;
  border: 0;
  cursor: pointer;
  color: var(--acento);
  font-size: 0.875rem;
  font-weight: 700;
}
.alternable:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.flecha {
  width: 10px;
  height: 10px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
  transition: transform 0.15s ease;
}
.flecha.girada {
  transform: rotate(90deg);
}
.recuento {
  margin: 0 0 4px;
  font-size: 0.875rem;
  color: var(--gris);
}

/* Fragmentos: extractos del documento, con el número en el margen. */
.fragmentos {
  list-style: none;
  margin: 14px 0 0;
  padding: 0;
  max-width: var(--ancho-texto);
}
.fragmento {
  position: relative;
  margin: 0 0 12px;
  padding: 14px 18px 14px 44px;
  background: var(--hoja);
  border: 1px solid var(--linea);
  border-radius: 2px;
  scroll-margin: 24px;
}
.numero {
  position: absolute;
  left: 14px;
  top: 14px;
  font: 600 1rem/1.4 var(--lectura);
  color: var(--acento);
}
.fragmento.destacado {
  animation: subrayado 1.6s ease-out;
}
@keyframes subrayado {
  0%, 40% {
    border-color: var(--acento);
    box-shadow: inset 4px 0 0 var(--acento);
  }
  100% {
    border-color: var(--linea);
    box-shadow: inset 0 0 0 transparent;
  }
}

.cita {
  margin: 0 0 8px;
  display: flex;
  gap: 4px 12px;
  flex-wrap: wrap;
  align-items: baseline;
  font-size: 0.8125rem;
}
.cita a {
  color: var(--acento);
  font-weight: 700;
  text-decoration: none;
}
.cita a:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}
.cita a.via-app {
  font-weight: 400;
  color: var(--gris);
}
.copiada {
  color: var(--acento);
}
.aproximado {
  color: var(--aviso);
}
.ruta {
  width: 100%;
  margin: 0 0 10px;
  padding: 6px 8px;
  border: 1px solid var(--acento);
  border-radius: 4px;
  background: var(--papel);
  font: 0.75rem/1.4 var(--codigo);
}

.texto {
  margin: 0;
  font: 0.9375rem/1.65 var(--lectura);
}

.mas {
  margin-top: 8px;
  padding: 0;
  background: none;
  border: 0;
  color: var(--gris);
  font-size: 0.8125rem;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}
.mas:hover {
  color: var(--acento);
}
.completo {
  margin: 10px 0 0;
  padding: 12px 14px;
  background: var(--papel);
  border-radius: 2px;
  white-space: pre-wrap;
  font: 0.875rem/1.6 var(--lectura);
  overflow-x: auto;
}

/* Entrada */
.entrada {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 14px 0 22px;
  border-top: 1px solid var(--linea);
}
.campo-pregunta {
  position: relative;
  display: flex;
  flex: 1;
  min-width: 0;
}
.entrada input {
  flex: 1;
  min-width: 0;
  padding: 12px 14px 12px 40px;
  border: 1px solid var(--linea);
  border-radius: 8px;
  background: var(--hoja);
  font-size: 1rem;
}
.entrada input::placeholder {
  color: var(--gris);
  opacity: 0.8;
}
.entrada input:focus {
  outline: 2px solid var(--acento);
  outline-offset: -1px;
  border-color: var(--acento);
}
.entrada button {
  padding: 0 22px;
  border: 0;
  border-radius: 8px;
  background: var(--acento);
  color: var(--sobre-acento);
  font-weight: 700;
  cursor: pointer;
}
.entrada button:hover:not(:disabled) {
  filter: brightness(1.12);
}
.entrada button:disabled {
  opacity: 0.4;
  cursor: default;
}

.elegidos {
  display: flex;
  flex-basis: 100%;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.elegidos li {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 2px 4px 2px 10px;
  border: 1px solid var(--acento);
  border-radius: 999px;
  background: var(--acento-flojo);
  color: var(--acento);
  font-size: 0.75rem;
}
.elegidos li svg {
  flex: none;
  width: 13px;
  height: 13px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
}
.elegidos li span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.entrada .elegidos button {
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  padding: 0;
  border-radius: 50%;
  background: none;
  color: inherit;
  font-size: 0.625rem;
  font-weight: 400;
}
.entrada .elegidos button:hover {
  background: var(--acento);
  color: var(--sobre-acento);
  filter: none;
}
.acotada {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: -6px 0 10px;
  color: var(--gris);
  font-size: 0.75rem;
}
.acotada svg {
  flex: none;
  width: 13px;
  height: 13px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linejoin: round;
}
.oculto {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

@media (max-width: 560px) {
  .documentos {
    font-size: 0;
    gap: 0;
    padding: 6px;
  }
}
</style>
