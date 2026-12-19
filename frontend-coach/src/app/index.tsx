import React, { useState, useRef, useEffect } from 'react';
import {
  View,
  Text,
  StyleSheet,
  TextInput,
  TouchableOpacity,
  ScrollView,
  ActivityIndicator,
  KeyboardAvoidingView,
  Keyboard,
  Platform,
} from 'react-native';

import { API_BASE_URL } from '../constants/auth';

const API_BASE = API_BASE_URL;
const MONO_FONT = Platform.OS === 'ios' ? 'Menlo' : 'monospace';

interface Mensaje {
  rol: 'usuario' | 'ia';
  texto: string;
  accion?: 'consulta' | 'calendario_actualizado' | 'macrociclo_actualizado';
}

const MENSAJE_BIENVENIDA: Mensaje = {
  rol: 'ia',
  texto:
    '¡Hola! Soy tu **Director Deportivo** de VeloCoach Pro.\n\nPregúntame cualquier duda sobre tus entrenos, fatiga o nutrición sin miedo a que toque tu calendario, o pídeme directamente que planifique o adapte tu semana.',
};

const QUICK_PROMPTS = [
  '🗓️ Planifícame la semana',
  '📊 ¿Cómo estoy de forma esta semana?',
  '🦵 Piernas cargadas, adapta mi sesión de hoy',
  '🍼 Nutrición para mi salida larga',
  '🗺️ Estructura mi temporada por bloques',
];

// ============================================================================
// MOTOR RENDERIZADOR DE TEXTO LIMPIO PARA MÓVIL (SIN TABLAS INCÓMODAS)
// ============================================================================
function renderInlineText(texto: string, baseStyle: any, boldColor = '#fbbf24') {
  // Limpia backticks de código y soporta **negrita** y *cursiva*
  const limpio = texto.replace(/`([^`]+)`/g, '$1');
  const partes = limpio.split(/(\*\*.*?\*\*|\*[^*\n]+?\*)/g);
  return partes.map((parte, idx) => {
    if (parte.startsWith('**') && parte.endsWith('**') && parte.length > 4) {
      return (
        <Text key={idx} style={[baseStyle, { fontWeight: '800', color: boldColor }]}>
          {parte.slice(2, -2)}
        </Text>
      );
    }
    if (parte.startsWith('*') && parte.endsWith('*') && parte.length > 2) {
      return (
        <Text key={idx} style={[baseStyle, { fontStyle: 'italic', color: '#cbd5e1' }]}>
          {parte.slice(1, -1)}
        </Text>
      );
    }
    return (
      <Text key={idx} style={baseStyle}>
        {parte}
      </Text>
    );
  });
}

function RenderMarkdownMessage({ content }: { content: string }) {
  const lineas = content.split('\n');
  const elementos: React.ReactNode[] = [];
  let i = 0;

  while (i < lineas.length) {
    const linea = lineas[i].trim();

    // 1. Si llegara alguna tabla Markdown, la convertimos en tarjetas apiladas legibles en móvil
    if (linea.startsWith('|') && linea.endsWith('|')) {
      const filasTabla: string[][] = [];
      while (i < lineas.length && lineas[i].trim().startsWith('|')) {
        const filaRaw = lineas[i].trim();
        if (!/^\|[\s\-:|]+\|$/.test(filaRaw)) {
          const celdas = filaRaw
            .split('|')
            .slice(1, -1)
            .map((c) => c.trim());
          if (celdas.length > 0) filasTabla.push(celdas);
        }
        i++;
      }

      if (filasTabla.length > 1) {
        const cabecera = filasTabla[0].map((c) => c.replace(/\*\*/g, ''));
        const cuerpo = filasTabla.slice(1);
        elementos.push(
          <View key={`cards-${i}`} style={{ gap: 8, marginVertical: 8 }}>
            {cuerpo.map((fila, rIdx) => (
              <View key={rIdx} style={styles.mdRowCard}>
                <Text style={styles.mdRowCardTitle}>
                  {renderInlineText(fila[0] || '', styles.mdRowCardTitle, '#34d399')}
                </Text>
                <Text style={styles.mdRowCardBody}>
                  {fila
                    .slice(1)
                    .map((val, cIdx) => {
                      const colName = cabecera[cIdx + 1];
                      const cleanVal = val.replace(/\*\*/g, '');
                      return colName ? `${colName}: ${cleanVal}` : cleanVal;
                    })
                    .join(' · ')}
                </Text>
              </View>
            ))}
          </View>
        );
      }
      continue;
    }

    // 2. Separadores horizontales ---
    if (/^[-_*]{3,}$/.test(linea)) {
      elementos.push(<View key={`hr-${i}`} style={styles.mdDivider} />);
      i++;
      continue;
    }

    // 3. Saltos de línea vacíos (respiración entre párrafos)
    if (linea === '') {
      elementos.push(<View key={`space-${i}`} style={{ height: 8 }} />);
      i++;
      continue;
    }

    // 4. Títulos ### o ##
    if (linea.startsWith('### ') || linea.startsWith('## ') || linea.startsWith('# ')) {
      const tituloLimpio = linea.replace(/^#{1,3}\s+/, '').replace(/\*\*/g, '');
      elementos.push(
        <View key={`h3-${i}`} style={styles.mdHeaderBox}>
          <Text style={styles.mdHeaderText}>{tituloLimpio}</Text>
        </View>
      );
      i++;
      continue;
    }

    // 5. Listas numeradas (1. texto)
    const numMatch = linea.match(/^(\d+)\.\s+(.*)$/);
    if (numMatch) {
      elementos.push(
        <View key={`ol-${i}`} style={styles.mdBulletRow}>
          <Text style={styles.mdNumberDot}>{numMatch[1]}.</Text>
          <Text style={[styles.msgIaText, { flex: 1 }]}>
            {renderInlineText(numMatch[2], styles.msgIaText, '#fbbf24')}
          </Text>
        </View>
      );
      i++;
      continue;
    }

    // 6. Viñetas (- texto o * texto)
    if (linea.startsWith('- ') || linea.startsWith('* ') || linea.startsWith('• ')) {
      const textoViñeta = linea.slice(2);
      elementos.push(
        <View key={`li-${i}`} style={styles.mdBulletRow}>
          <Text style={styles.mdBulletDot}>•</Text>
          <Text style={[styles.msgIaText, { flex: 1 }]}>
            {renderInlineText(textoViñeta, styles.msgIaText, '#fbbf24')}
          </Text>
        </View>
      );
      i++;
      continue;
    }

    // 7. Párrafo normal con soporte para **negritas** y *cursiva*
    elementos.push(
      <Text key={`p-${i}`} style={[styles.msgIaText, { marginBottom: 6 }]}>
        {renderInlineText(linea, styles.msgIaText, '#34d399')}
      </Text>
    );
    i++;
  }

  return <View>{elementos}</View>;
}

// ============================================================================
// COMPONENTE PRINCIPAL DE LA PANTALLA DE CHAT
// ============================================================================
export default function ChatCoachScreen() {
  const [mensajes, setMensajes] = useState<Mensaje[]>([MENSAJE_BIENVENIDA]);
  const [input, setInput] = useState('');
  const [enviando, setEnviando] = useState(false);
  const scrollRef = useRef<any>(null);

  const reiniciarChat = () => {
    setMensajes([MENSAJE_BIENVENIDA]);
  };

  // Auto-scroll hacia abajo cuando se abre el teclado para ver siempre lo que escribes
  useEffect(() => {
    const sub = Keyboard.addListener('keyboardDidShow', () => {
      setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 100);
    });
    return () => sub.remove();
  }, []);

  const enviarMensaje = async (textoManual?: string) => {
    const textoEnviar = (textoManual ?? input).trim();
    if (!textoEnviar || enviando) return;

    const historialPrevio = [...mensajes];
    setMensajes((prev) => [...prev, { rol: 'usuario', texto: textoEnviar }]);
    if (!textoManual) setInput('');
    setEnviando(true);

    try {
      const respuesta = await fetch(`${API_BASE}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          texto: textoEnviar,
          historial: historialPrevio.map((m) => ({ rol: m.rol, texto: m.texto })),
        }),
      });

      const data = await respuesta.json().catch(() => ({}));
      if (!respuesta.ok) {
        setMensajes((prev) => [
          ...prev,
          { rol: 'ia', texto: data.detail || `Error del servidor (${respuesta.status}). Inténtalo de nuevo.` },
        ]);
        return;
      }

      const textoRespuesta =
        data.respuesta || data.error_interno || 'No se pudo obtener respuesta del servidor.';

      setMensajes((prev) => [
        ...prev,
        {
          rol: 'ia',
          texto: textoRespuesta,
          accion: data.accion_realizada,
        },
      ]);
    } catch (error) {
      setMensajes((prev) => [
        ...prev,
        { rol: 'ia', texto: 'Error de conexión con el servidor en Render.' },
      ]);
    } finally {
      setEnviando(false);
      setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 150);
    }
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
      keyboardVerticalOffset={Platform.OS === 'ios' ? 90 : 25}
    >
      {/* CABECERA CON ESPACIO RESERVADO A LA DERECHA PARA NO CHOCAR */}
      <View style={styles.header}>
        <View style={styles.avatarCoach}>
          <Text style={{ fontSize: 18 }}>🎧</Text>
        </View>
        <View style={{ flex: 1 }}>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <Text style={styles.headerTitle}>Director Deportivo IA</Text>
            <View style={styles.liveBadge}>
              <Text style={styles.liveBadgeText}>EN VIVO</Text>
            </View>
          </View>
          <Text style={styles.headerSub} numberOfLines={1}>
            Tu entrenador conectado a tus datos en vivo
          </Text>
        </View>
        <TouchableOpacity style={styles.resetBtn} onPress={reiniciarChat} disabled={enviando}>
          <Text style={styles.resetBtnText}>↺ Nuevo</Text>
        </TouchableOpacity>
      </View>

      {/* BARRA DE CONSULTAS TÁCTICAS RÁPIDAS */}
      <View style={styles.quickPromptsBar}>
        <Text style={styles.quickPromptsLabel}>CONSULTAS TÁCTICAS RÁPIDAS:</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 8 }}>
          {QUICK_PROMPTS.map((q, idx) => (
            <TouchableOpacity
              key={idx}
              style={styles.quickChip}
              onPress={() => enviarMensaje(q)}
            >
              <Text style={styles.quickChipText}>{q}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      </View>

      {/* LISTA DE MENSAJES */}
      <ScrollView
        ref={scrollRef}
        style={{ flex: 1 }}
        contentContainerStyle={styles.chatContainer}
        keyboardShouldPersistTaps="handled"
        onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: true })}
      >
        {mensajes.map((m, idx) => {
          const esUsuario = m.rol === 'usuario';
          return (
            <View
              key={idx}
              style={[
                styles.msgRow,
                esUsuario ? { justifyContent: 'flex-end' } : { justifyContent: 'flex-start' },
              ]}
            >
              {!esUsuario && (
                <View style={styles.iaMiniBadge}>
                  <Text style={{ fontSize: 12 }}>🚴‍♂️</Text>
                </View>
              )}
              <View
                style={[
                  styles.msgBubble,
                  esUsuario ? styles.msgUserBubble : styles.msgIaBubble,
                ]}
              >
                {esUsuario ? (
                  <Text style={styles.msgUserText}>{m.texto}</Text>
                ) : (
                  <>
                    {m.accion && (
                      <View
                        style={[
                          styles.actionBadge,
                          m.accion === 'calendario_actualizado'
                            ? styles.actionBadgeCalendar
                            : m.accion === 'macrociclo_actualizado'
                            ? styles.actionBadgeMacro
                            : styles.actionBadgeConsulta,
                        ]}
                      >
                        <Text style={styles.actionBadgeText}>
                          {m.accion === 'calendario_actualizado'
                            ? '📅 Agenda actualizada'
                            : m.accion === 'macrociclo_actualizado'
                            ? '🗺️ Macrociclo actualizado'
                            : '💬 Consulta (Agenda sin cambios)'}
                        </Text>
                      </View>
                    )}
                    <RenderMarkdownMessage content={m.texto} />
                  </>
                )}
              </View>
            </View>
          );
        })}

        {enviando && (
          <View style={styles.loadingBubble}>
            <ActivityIndicator size="small" color="#10b981" />
            <Text style={styles.loadingBubbleText}>
              Analizando FTP, zonas Coggan y actualizando base de datos...
            </Text>
          </View>
        )}
      </ScrollView>

      {/* BARRA DE ESCRITURA SIEMPRE VISIBLE ENCIMA DEL TECLADO */}
      <View style={styles.inputBar}>
        <TextInput
          style={styles.textInput}
          value={input}
          onChangeText={setInput}
          onFocus={() => setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 200)}
          placeholder="Pregúntale a tu entrenador sobre vatios, fatiga o tu semana..."
          placeholderTextColor="#64748b"
          multiline
        />
        <TouchableOpacity
          style={[styles.sendBtn, enviando && { opacity: 0.5 }]}
          onPress={() => enviarMensaje()}
          disabled={enviando}
        >
          <Text style={styles.sendBtnText}>➤</Text>
        </TouchableOpacity>
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#020617', paddingTop: 42 },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#0f172a',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderColor: '#1e293b',
    gap: 12,
  },
  avatarCoach: {
    width: 38,
    height: 38,
    borderRadius: 12,
    backgroundColor: '#10b981',
    alignItems: 'center',
    justifyContent: 'center',
  },
  headerTitle: { fontSize: 15, fontWeight: '900', color: '#ffffff' },
  liveBadge: {
    backgroundColor: 'rgba(16,185,129,0.2)',
    borderColor: 'rgba(16,185,129,0.4)',
    borderWidth: 1,
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 99,
  },
  liveBadgeText: { color: '#34d399', fontSize: 9, fontWeight: '800', fontFamily: MONO_FONT },
  headerSub: { fontSize: 11, color: '#94a3b8', marginTop: 2 },
  resetBtn: {
    backgroundColor: '#1e293b',
    borderColor: '#334155',
    borderWidth: 1,
    paddingHorizontal: 9,
    paddingVertical: 6,
    borderRadius: 10,
  },
  resetBtnText: { color: '#cbd5e1', fontSize: 11, fontWeight: '800' },
  actionBadge: {
    alignSelf: 'flex-start',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 8,
    borderWidth: 1,
    marginBottom: 8,
  },
  actionBadgeConsulta: {
    backgroundColor: 'rgba(56,189,248,0.12)',
    borderColor: 'rgba(56,189,248,0.35)',
  },
  actionBadgeCalendar: {
    backgroundColor: 'rgba(16,185,129,0.15)',
    borderColor: 'rgba(16,185,129,0.45)',
  },
  actionBadgeMacro: {
    backgroundColor: 'rgba(251,191,36,0.14)',
    borderColor: 'rgba(251,191,36,0.4)',
  },
  actionBadgeText: { color: '#e2e8f0', fontSize: 10, fontWeight: '800', fontFamily: MONO_FONT },

  quickPromptsBar: {
    backgroundColor: 'rgba(15,23,42,0.75)',
    borderBottomWidth: 1,
    borderColor: '#1e293b',
    paddingVertical: 8,
    paddingHorizontal: 12,
  },
  quickPromptsLabel: {
    fontSize: 9,
    fontWeight: '800',
    color: '#94a3b8',
    marginBottom: 6,
    letterSpacing: 0.5,
  },
  quickChip: {
    backgroundColor: '#020617',
    borderColor: '#1e293b',
    borderWidth: 1,
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 12,
  },
  quickChipText: { color: '#cbd5e1', fontSize: 11, fontWeight: '700' },

  chatContainer: { padding: 12, paddingBottom: 24, gap: 12 },
  msgRow: { flexDirection: 'row', alignItems: 'flex-start', gap: 8 },
  iaMiniBadge: {
    width: 26,
    height: 26,
    borderRadius: 8,
    backgroundColor: 'rgba(16,185,129,0.18)',
    borderColor: 'rgba(16,185,129,0.4)',
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 2,
  },
  msgBubble: { borderRadius: 16, padding: 12 },
  msgUserBubble: { maxWidth: '82%', backgroundColor: '#10b981', borderTopRightRadius: 4 },
  msgIaBubble: {
    flex: 1,
    backgroundColor: '#0f172a',
    borderColor: '#1e293b',
    borderWidth: 1,
    borderTopLeftRadius: 4,
  },
  msgUserText: { color: '#020617', fontSize: 13.5, fontWeight: '700', lineHeight: 20 },
  msgIaText: { color: '#e2e8f0', fontSize: 13.5, lineHeight: 21 },

  // Estilos Markdown limpios para móvil
  mdHeaderBox: {
    backgroundColor: 'rgba(16,185,129,0.12)',
    borderLeftWidth: 3,
    borderLeftColor: '#10b981',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 6,
    marginTop: 10,
    marginBottom: 8,
  },
  mdHeaderText: { fontSize: 14, fontWeight: '900', color: '#ffffff' },
  mdBulletRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 7,
    marginBottom: 6,
    paddingLeft: 2,
  },
  mdBulletDot: { color: '#10b981', fontSize: 14, fontWeight: '900', lineHeight: 21 },
  mdNumberDot: { color: '#38bdf8', fontSize: 13, fontWeight: '900', lineHeight: 21, minWidth: 18 },
  mdDivider: { height: 1, backgroundColor: '#1e293b', marginVertical: 10 },
  mdRowCard: {
    backgroundColor: '#020617',
    borderColor: '#1e293b',
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
  },
  mdRowCardTitle: { fontSize: 13, fontWeight: '900', color: '#34d399', marginBottom: 3 },
  mdRowCardBody: { fontSize: 12, color: '#cbd5e1', lineHeight: 18 },
  mdTableWrapper: {
    marginVertical: 8,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#1e293b',
    backgroundColor: '#020617',
  },
  mdTable: { flexDirection: 'column' },
  mdTableHeaderRow: {
    flexDirection: 'row',
    backgroundColor: 'rgba(16,185,129,0.18)',
    borderBottomWidth: 1,
    borderColor: '#1e293b',
  },
  mdTableRow: {
    flexDirection: 'row',
    borderBottomWidth: 1,
    borderColor: '#0f172a',
  },
  mdTableCell: {
    paddingHorizontal: 8,
    paddingVertical: 7,
    justifyContent: 'center',
    borderRightWidth: 1,
    borderColor: '#1e293b',
  },
  mdTableHeaderText: {
    fontSize: 11,
    fontWeight: '900',
    color: '#34d399',
    fontFamily: MONO_FONT,
  },
  mdTableCellText: {
    fontSize: 11,
    color: '#e2e8f0',
    lineHeight: 16,
  },

  loadingBubble: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    backgroundColor: '#0f172a',
    borderColor: '#1e293b',
    borderWidth: 1,
    borderRadius: 14,
    padding: 12,
    alignSelf: 'flex-start',
  },

  loadingBubbleText: { flex: 1, color: '#94a3b8', fontSize: 12, fontFamily: MONO_FONT, lineHeight: 18 },

  inputBar: {
    backgroundColor: '#0f172a',
    borderTopWidth: 1,
    borderColor: '#1e293b',
    paddingHorizontal: 10,
    paddingVertical: 8,
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: 8,
  },
  textInput: {
    flex: 1,
    backgroundColor: '#020617',
    borderColor: '#334155',
    borderWidth: 1,
    borderRadius: 14,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#ffffff',
    fontSize: 13,
    maxHeight: 95,
  },
  sendBtn: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: '#10b981',
    alignItems: 'center',
    justifyContent: 'center',
  },
  sendBtnText: { color: '#020617', fontSize: 16, fontWeight: '900' },
});