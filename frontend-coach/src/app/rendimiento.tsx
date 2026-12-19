import React, { useCallback, useState } from 'react';
import {
  StyleSheet,
  Text,
  View,
  ScrollView,
  ActivityIndicator,
  TouchableOpacity,
  Dimensions,
  RefreshControl,
  Linking,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { LineChart } from 'react-native-gifted-charts';
import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from 'expo-router';
import { API_BASE_URL } from '../constants/auth';

const screenWidth = Dimensions.get('window').width;
const API_BASE = API_BASE_URL;

const POWER_ZONES = [
  { z: 'Z1', name: 'Recuperación Activa', minPct: 0, maxPct: 55, color: '#94a3b8' },
  { z: 'Z2', name: 'Resistencia Aeróbica (FatMax <LT1)', minPct: 56, maxPct: 75, color: '#38bdf8' },
  { z: 'Z3', name: 'Tempo / Aeróbico Intensivo', minPct: 76, maxPct: 90, color: '#10b981' },
  { z: 'SS', name: 'Sweet Spot (Sub-Umbral)', minPct: 88, maxPct: 94, color: '#84cc16' },
  { z: 'Z4', name: 'Umbral de Lactato (MLSS / FTP)', minPct: 91, maxPct: 105, color: '#f59e0b' },
  { z: 'Z5', name: 'VO2 Máx (Capacidad Aeróbica)', minPct: 106, maxPct: 120, color: '#f97316' },
  { z: 'Z6', name: 'Capacidad Anaeróbica (W\')', minPct: 121, maxPct: 150, color: '#ef4444' },
];

export default function RendimientoScreen() {
  const [stats, setStats] = useState<any>(null);
  const [cargando, setCargando] = useState(true);
  const [sincronizando, setSincronizando] = useState(false);
  const [mostrarBibliografia, setMostrarBibliografia] = useState(false);

  const cargarEstadisticas = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/stats?t=${Date.now()}`);
      if (!res.ok) return;
      const data = await res.json();
      if (!data.error) {
        setStats(data);
      }
    } catch (error) {
      console.error('Error cargando estadísticas:', error);
    } finally {
      setCargando(false);
    }
  }, []);

  const sincronizarConIntervals = async () => {
    setSincronizando(true);
    try {
      await fetch(`${API_BASE}/sync`, { method: 'POST' });
      await cargarEstadisticas();
    } catch (error) {
      console.error('Error sincronizando:', error);
    } finally {
      setSincronizando(false);
    }
  };

  useFocusEffect(
    useCallback(() => {
      cargarEstadisticas();
    }, [cargarEstadisticas])
  );

  if (cargando) {
    return (
      <View style={styles.loadingContainer}>
        <ActivityIndicator size="large" color="#38bdf8" />
        <Text style={styles.loadingText}>Calculando PMC, CP/W&apos;, Polarization-Index y Plews HRV...</Text>
      </View>
    );
  }

  const ctl = stats?.fitness_ctl ?? 0;
  const atl = stats?.fatiga_atl ?? 0;
  const tsb = stats?.frescura_tsb ?? 0;
  const ftp = stats?.ftp_actual || 305;
  const cp = stats?.cp_actual || Math.round(ftp * 0.98);
  const peso = stats?.peso_actual || 71.0;
  const wkg = stats?.wkg_actual ? Number(stats.wkg_actual).toFixed(2) : (ftp / peso).toFixed(2);
  const readiness = stats?.readiness || {};
  const perfilPotencia = stats?.perfil_potencia || {};
  const eficiencia = stats?.eficiencia_aerobica || {};
  const referencias: any[] = Array.isArray(stats?.referencias_cientificas) ? stats.referencias_cientificas : [];

  const niveles = stats?.niveles_progresion || {
    resistencia_z2: 4.5,
    tempo_torque: 4.0,
    sweet_spot: 4.5,
    umbral_ftp: 4.2,
    vo2max: 3.8,
    durabilidad_kj: 4.1,
    distribucion: {
      z1_z2_pct: 78,
      z3_z4_pct: 15,
      z5_pct: 7,
      polarization_index: 1.56,
      modelo: 'Piramidal Científico',
      fuente_tid: 'Estimación base',
    },
  };

  const tsbState =
    tsb > 15
      ? { label: 'Transición / Pérdida carga', color: '#94a3b8' }
      : tsb >= 5
      ? { label: 'Frescura Óptima (Taper / Pico)', color: '#10b981' }
      : tsb >= -10
      ? { label: 'Zona Neutra de Mantenimiento', color: '#38bdf8' }
      : tsb >= -25
      ? { label: 'Sobrecarga Productiva Óptima', color: '#f59e0b' }
      : { label: 'Riesgo de Sobreentrenamiento', color: '#ef4444' };

  const NIVELES_ITEMS = [
    { label: 'Resistencia Z2 / FatMax (<LT1)', val: niveles.resistencia_z2, color: '#38bdf8' },
    { label: 'Fuerza-Resistencia / Torque', val: niveles.tempo_torque, color: '#10b981' },
    { label: 'Sweet Spot (88-94% FTP)', val: niveles.sweet_spot, color: '#84cc16' },
    { label: 'Umbral de Lactato (MLSS / FTP)', val: niveles.umbral_ftp, color: '#f59e0b' },
    { label: 'Capacidad Aeróbica (VO2max)', val: niveles.vo2max, color: '#f97316' },
    { label: 'Durabilidad (kJ/kg — Maunder 2021)', val: niveles.durabilidad_kj, color: '#a855f7' },
  ];

  const piVal = niveles?.distribucion?.polarization_index;

  return (
    <SafeAreaView style={styles.safeArea} edges={['top']}>
      <ScrollView
        style={styles.container}
        contentContainerStyle={{ paddingBottom: 110 }}
        showsVerticalScrollIndicator={false}
        refreshControl={<RefreshControl refreshing={sincronizando} onRefresh={sincronizarConIntervals} tintColor="#38bdf8" />}
      >
        {/* CABECERA */}
        <View style={styles.headerRow}>
          <View>
            <Text style={styles.eyebrow}>SCIENTIFIC PERFORMANCE LAB</Text>
            <Text style={styles.headerTitle}>Fisiología y Evidencia</Text>
          </View>
          <TouchableOpacity style={styles.syncBtn} onPress={sincronizarConIntervals} disabled={sincronizando}>
            {sincronizando ? (
              <ActivityIndicator size="small" color="#042f2e" />
            ) : (
              <>
                <Ionicons name="sync" size={16} color="#042f2e" />
                <Text style={styles.syncBtnText}>Sync ICU</Text>
              </>
            )}
          </TouchableOpacity>
        </View>

        {/* TARJETA DE PERFIL BIOENERGÉTICO (FTP, CP, W', FENOTIPO) */}
        <View style={styles.profileBanner}>
          <View style={styles.profileMain}>
            <Text style={styles.profileLabel}>PERFIL BIOENERGÉTICO (FTP / CP / W&apos;)</Text>
            <View style={{ flexDirection: 'row', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
              <Text style={styles.profileFtp}>{ftp}W</Text>
              <Text style={styles.profileWkg}>{wkg} W/kg</Text>
              <Text style={styles.profileCpTag}>CP {cp}W • W&apos; {perfilPotencia.w_prime_kj || '19.5'} kJ</Text>
            </View>
            <Text style={styles.profileSub}>
              Peso: {peso} kg • LTHR: {stats?.lthr_actual || 178} bpm • FC Máx: {stats?.max_hr_actual || 200} bpm
            </Text>
            {perfilPotencia.fenotipo && (
              <Text style={styles.phenotypeText}>
                🧬 {perfilPotencia.fenotipo} — Limitante: {perfilPotencia.limitante_principal}
              </Text>
            )}
          </View>
          <View style={styles.tsbBadgeBox}>
            <Text style={styles.tsbBadgeTitle}>FORMA BANISTER</Text>
            <View style={[styles.tsbPill, { borderColor: tsbState.color }]}>
              <View style={[styles.tsbDot, { backgroundColor: tsbState.color }]} />
              <Text style={[styles.tsbPillText, { color: tsbState.color }]}>{tsbState.label}</Text>
            </View>
          </View>
        </View>

        {/* TARJETAS PMC (CTL, ATL, TSB) */}
        <View style={styles.kpiRow}>
          <View style={[styles.kpiCard, { borderTopColor: '#38bdf8' }]}>
            <Text style={styles.kpiTitle}>FITNESS (CTL)</Text>
            <Text style={[styles.kpiValue, { color: '#38bdf8' }]}>{ctl}</Text>
            <Text style={styles.kpiSub}>τ = 42d (Ramp {readiness.ramp_rate >= 0 ? '+' : ''}{readiness.ramp_rate ?? 0})</Text>
          </View>
          <View style={[styles.kpiCard, { borderTopColor: '#f43f5e' }]}>
            <Text style={styles.kpiTitle}>FATIGA (ATL)</Text>
            <Text style={[styles.kpiValue, { color: '#f43f5e' }]}>{atl}</Text>
            <Text style={styles.kpiSub}>τ = 7d (Aguda)</Text>
          </View>
          <View style={[styles.kpiCard, { borderTopColor: tsbState.color }]}>
            <Text style={styles.kpiTitle}>FORMA (TSB)</Text>
            <Text style={[styles.kpiValue, { color: tsbState.color }]}>{tsb > 0 ? `+${tsb}` : tsb}</Text>
            <Text style={styles.kpiSub}>CTL − ATL</Text>
          </View>
        </View>

        {/* TARJETA READINESS AUTONÓMICO (PLEWS 2013 + FOSTER 1998 + IMPELLIZZERI 2020) */}
        <View style={[styles.zonesCard, { borderColor: readiness.color || '#1e293b' }]}>
          <View style={styles.cardHeaderInline}>
            <Ionicons name="pulse" size={18} color={readiness.color || '#10b981'} />
            <Text style={styles.cardTitle}>Readiness Autonómico &amp; Carga</Text>
            <View style={[styles.miniPill, { borderColor: readiness.color || '#10b981', marginLeft: 'auto' }]}>
              <Text style={[styles.miniPillText, { color: readiness.color || '#10b981' }]}>
                {readiness.veredicto || 'TRAIN HARD'} ({readiness.score ?? 78}%)
              </Text>
            </View>
          </View>
          <Text style={styles.zonesSubtitle}>{readiness.estado_autonomico || 'Sistema nervioso evaluado por PMC + Foster.'}</Text>

          <View style={styles.scienceGrid}>
            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>HRV 7d / 60d (Plews)</Text>
              <Text style={styles.scienceVal}>
                {readiness.hrv_7d ? `${readiness.hrv_7d} / ${readiness.hrv_60d} ms` : 'Sin HRV'}
              </Text>
              <Text style={styles.scienceHint}>
                {readiness.hrv_cv_7d_pct !== null && readiness.hrv_cv_7d_pct !== undefined
                  ? `CV 7d: ${readiness.hrv_cv_7d_pct}% (Z=${readiness.hrv_zscore ?? 0})`
                  : 'SWC ±0.5 SD (60d)'}
              </Text>
            </View>

            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Monotonía (Foster 1998)</Text>
              <Text style={[styles.scienceVal, (readiness.monotonia_foster || 0) > 2.0 && { color: '#f43f5e' }]}>
                {readiness.monotonia_foster !== null && readiness.monotonia_foster !== undefined
                  ? `${readiness.monotonia_foster}`
                  : 'N/A'}
              </Text>
              <Text style={styles.scienceHint}>
                {readiness.strain_foster ? `Strain: ${readiness.strain_foster} (óptimo ≤2.0)` : 'Contraste duro/suave'}
              </Text>
            </View>

            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>FC Reposo &amp; Sueño</Text>
              <Text style={styles.scienceVal}>
                {stats?.resting_hr ? `${stats.resting_hr} bpm` : '—'} • {stats?.sleep_hours ? `${stats.sleep_hours}h` : '—'}
              </Text>
              <Text style={styles.scienceHint}>
                {readiness.rhr_60d ? `Base 60d: ${readiness.rhr_60d} bpm` : 'Wellness Intervals.icu'}
              </Text>
            </View>

            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Ratio ATL/CTL*</Text>
              <Text style={styles.scienceVal}>{readiness.acwr ?? '1.00'}</Text>
              <Text style={styles.scienceHint}>*Contexto (Impellizzeri 2020)</Text>
            </View>
          </View>
        </View>

        {/* EFICIENCIA AERÓBICA (EF, Pw:Hr) Y DURABILIDAD EN kJ/kg (MAUNDER 2021 / MATEO-MARCH 2024) */}
        <View style={styles.zonesCard}>
          <View style={styles.cardHeaderInline}>
            <Ionicons name="speedometer" size={18} color="#38bdf8" />
            <Text style={styles.cardTitle}>Eficiencia Aeróbica &amp; Durabilidad (kJ/kg)</Text>
          </View>
          <View style={styles.scienceGrid}>
            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Factor Eficiencia (EF)</Text>
              <Text style={styles.scienceVal}>{eficiencia.ef_actual ?? 'N/A'}</Text>
              <Text style={styles.scienceHint}>
                {eficiencia.ef_tendencia_pct !== null && eficiencia.ef_tendencia_pct !== undefined
                  ? `Tendencia 14d: ${eficiencia.ef_tendencia_pct >= 0 ? '+' : ''}${eficiencia.ef_tendencia_pct}%`
                  : 'NP / FC media'}
              </Text>
            </View>
            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Deriva Z2 (Pw:Hr)</Text>
              <Text style={[styles.scienceVal, (eficiencia.desacoplamiento_z2_pct || 0) > 5 && { color: '#f59e0b' }]}>
                {eficiencia.desacoplamiento_z2_pct !== null && eficiencia.desacoplamiento_z2_pct !== undefined
                  ? `${eficiencia.desacoplamiento_z2_pct}%`
                  : 'N/A'}
              </Text>
              <Text style={styles.scienceHint}>Óptimo ≤ 5.0% (&gt;75 min)</Text>
            </View>
            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Pico Durabilidad</Text>
              <Text style={[styles.scienceVal, { color: '#c084fc' }]}>
                {eficiencia.max_kj_kg ? `${eficiencia.max_kj_kg} kJ/kg` : 'N/A'}
              </Text>
              <Text style={styles.scienceHint}>
                {eficiencia.salidas_20_kj_kg ?? 0} salidas ≥20 kJ/kg
              </Text>
            </View>
            <View style={styles.scienceBox}>
              <Text style={styles.scienceLabel}>Pw:Hr Fatigado</Text>
              <Text style={styles.scienceVal}>
                {eficiencia.desacoplamiento_fatigado_pct !== null && eficiencia.desacoplamiento_fatigado_pct !== undefined
                  ? `${eficiencia.desacoplamiento_fatigado_pct}%`
                  : 'N/A'}
              </Text>
              <Text style={styles.scienceHint}>En fondos ≥18 kJ/kg</Text>
            </View>
          </View>
          <Text style={[styles.zonesSubtitle, { marginTop: 8, marginBottom: 0 }]}>
            {eficiencia.estado_base_aerobica} • {eficiencia.durabilidad_resumen}
          </Text>
        </View>

        {/* NIVELES DE PROGRESIÓN + POLARIZATION-INDEX (SEILER 2010 / TREFF 2019) */}
        <View style={styles.zonesCard}>
          <View style={styles.cardHeaderInline}>
            <Ionicons name="cellular" size={18} color="#10b981" />
            <Text style={styles.cardTitle}>Progresión &amp; TID (Seiler / Treff 2019)</Text>
          </View>
          <Text style={styles.zonesSubtitle}>
            Modelo:{' '}
            <Text style={{ color: '#38bdf8', fontWeight: '800' }}>{niveles?.distribucion?.modelo}</Text> •{' '}
            {niveles?.distribucion?.z1_z2_pct}% Z1 / {niveles?.distribucion?.z3_z4_pct}% Z2 /{' '}
            {niveles?.distribucion?.z5_pct}% Z3
            {piVal !== undefined && piVal !== null ? ` • PI = ${piVal} a.U. (>2.0 = Polarizado)` : ''}.{'\n'}
            <Text style={{ color: '#64748b', fontSize: 10 }}>Fuente: {niveles?.distribucion?.fuente_tid || 'Últimos 42 días'}</Text>
          </Text>

          {NIVELES_ITEMS.map((item) => (
            <View key={item.label} style={{ marginBottom: 12 }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 }}>
                <Text style={{ color: '#e2e8f0', fontSize: 12, fontWeight: '700' }}>{item.label}</Text>
                <Text style={{ color: item.color, fontSize: 12, fontWeight: '900' }}>Nivel {item.val}</Text>
              </View>
              <View style={{ height: 8, backgroundColor: '#1e293b', borderRadius: 6, overflow: 'hidden' }}>
                <View
                  style={{
                    width: `${Math.min(100, Math.max(10, Number(item.val) * 10))}%`,
                    height: '100%',
                    backgroundColor: item.color,
                    borderRadius: 6,
                  }}
                />
              </View>
            </View>
          ))}
        </View>

        {/* GRÁFICA PMC */}
        <View style={styles.chartCard}>
          <View style={styles.chartHeader}>
            <Text style={styles.cardTitle}>Curva Banister / Coggan (PMC 30d)</Text>
            <View style={styles.legendRow}>
              <View style={styles.legendItem}>
                <View style={[styles.legendDot, { backgroundColor: '#38bdf8' }]} />
                <Text style={styles.legendText}>CTL (Fitness)</Text>
              </View>
              <View style={styles.legendItem}>
                <View style={[styles.legendDot, { backgroundColor: '#f43f5e' }]} />
                <Text style={styles.legendText}>ATL (Fatiga)</Text>
              </View>
            </View>
          </View>

          {stats?.grafica_ctl && stats.grafica_ctl.length > 0 ? (
            <View style={{ overflow: 'hidden', alignItems: 'center' }}>
              <LineChart
                data={stats.grafica_ctl}
                data2={stats.grafica_atl}
                height={185}
                width={screenWidth - 84}
                spacing={Math.max(18, Math.floor((screenWidth - 105) / Math.max(1, stats.grafica_ctl.length)))}
                initialSpacing={10}
                endSpacing={10}
                color1="#38bdf8"
                color2="#f43f5e"
                textColor1="#94a3b8"
                dataPointsColor1="#38bdf8"
                dataPointsColor2="#f43f5e"
                thickness={2.5}
                hideRules
                yAxisColor="#1e293b"
                xAxisColor="#1e293b"
                yAxisTextStyle={{ color: '#64748b', fontSize: 10 }}
                xAxisLabelTextStyle={{ color: '#64748b', fontSize: 8 }}
                curved
                areaChart
                startFillColor1="#38bdf8"
                startOpacity1={0.22}
                endOpacity1={0.0}
                startFillColor2="#f43f5e"
                startOpacity2={0.14}
                endOpacity2={0.0}
              />
            </View>
          ) : (
            <Text style={styles.noDataText}>Sincroniza con Intervals.icu para visualizar la curva PMC.</Text>
          )}
        </View>

        {/* TABLA DE ZONAS DE POTENCIA COGGAN */}
        <View style={styles.zonesCard}>
          <View style={styles.cardHeaderInline}>
            <Ionicons name="flash" size={18} color="#f59e0b" />
            <Text style={styles.cardTitle}>Zonas de Potencia Coggan (Base {ftp}W)</Text>
          </View>

          {POWER_ZONES.map((z) => {
            const minW = Math.round((ftp * z.minPct) / 100);
            const maxW = Math.round((ftp * z.maxPct) / 100);
            return (
              <View key={z.z} style={styles.zoneRow}>
                <View style={[styles.zoneBadge, { backgroundColor: z.color }]}>
                  <Text style={styles.zoneBadgeText}>{z.z}</Text>
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={styles.zoneName}>{z.name}</Text>
                  <Text style={styles.zonePct}>
                    {z.minPct}% - {z.maxPct}% FTP
                  </Text>
                </View>
                <Text style={styles.zoneWatts}>
                  {minW} - {maxW} W
                </Text>
              </View>
            );
          })}
        </View>

        {/* DIAGNÓSTICO DEL ENTRENADOR IA */}
        <View style={styles.aiCard}>
          <View style={styles.cardHeaderInline}>
            <Ionicons name="analytics" size={18} color="#10b981" />
            <Text style={[styles.cardTitle, { color: '#10b981' }]}>Diagnóstico Fisiológico Basado en Evidencia</Text>
          </View>
          <Text style={styles.aiText}>{stats?.explicacion_ia || 'Sin análisis disponible.'}</Text>
        </View>

        {/* BIBLIOGRAFÍA CIENTÍFICA VERIFICADA (DOIs CLICABLES) */}
        {referencias.length > 0 && (
          <View style={[styles.zonesCard, { marginTop: 14, borderColor: '#1e3a5f' }]}>
            <TouchableOpacity
              style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}
              onPress={() => setMostrarBibliografia((v) => !v)}
            >
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8, flex: 1 }}>
                <Ionicons name="book" size={18} color="#38bdf8" />
                <Text style={styles.cardTitle}>Base Científica y DOIs ({referencias.length} estudios)</Text>
              </View>
              <Text style={{ color: '#38bdf8', fontSize: 12, fontWeight: '800' }}>
                {mostrarBibliografia ? 'Ocultar ▴' : 'Ver DOIs ▾'}
              </Text>
            </TouchableOpacity>

            <Text style={[styles.zonesSubtitle, { marginTop: 6, marginBottom: mostrarBibliografia ? 10 : 0 }]}>
              Algoritmos validados de GoldenCheetah (W&apos;bal diferencial, NP 30s, Banister PMC) y estudios revisados por pares que gobiernan tus planes.
            </Text>

            {mostrarBibliografia &&
              referencias.map((ref) => (
                <TouchableOpacity
                  key={ref.id}
                  style={styles.refCard}
                  onPress={() => ref.url && Linking.openURL(ref.url)}
                >
                  <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <Text style={styles.refAuthors} numberOfLines={1}>
                      {ref.autores} ({ref.anio})
                    </Text>
                    <View style={styles.gradeBadge}>
                      <Text style={styles.gradeBadgeText}>{ref.evidencia}</Text>
                    </View>
                  </View>
                  <Text style={styles.refTitle}>{ref.titulo}</Text>
                  <Text style={styles.refSummary}>{ref.resumen}</Text>
                  <Text style={styles.refDoi}>🔗 {ref.doi}</Text>
                </TouchableOpacity>
              ))}
          </View>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: '#060b14' },
  container: { flex: 1, paddingHorizontal: 16, paddingTop: 10 },
  loadingContainer: { flex: 1, backgroundColor: '#060b14', justifyContent: 'center', alignItems: 'center', padding: 20 },
  loadingText: { color: '#38bdf8', marginTop: 12, fontSize: 13, fontWeight: '600', textAlign: 'center' },

  headerRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 },
  eyebrow: { color: '#38bdf8', fontSize: 10, fontWeight: '900', letterSpacing: 1.2 },
  headerTitle: { color: '#f8fafc', fontSize: 24, fontWeight: '900' },
  syncBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: '#38bdf8',
    paddingHorizontal: 14,
    paddingVertical: 9,
    borderRadius: 12,
  },
  syncBtnText: { color: '#042f2e', fontWeight: '900', fontSize: 12 },

  profileBanner: {
    backgroundColor: '#0f172a',
    borderRadius: 18,
    padding: 16,
    borderWidth: 1,
    borderColor: '#1e293b',
    marginBottom: 14,
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    flexWrap: 'wrap',
    gap: 12,
  },
  profileMain: { flex: 1, minWidth: 200 },
  profileLabel: { color: '#64748b', fontSize: 10, fontWeight: '800', letterSpacing: 1 },
  profileFtp: { color: '#f8fafc', fontSize: 30, fontWeight: '900' },
  profileWkg: { color: '#10b981', fontSize: 16, fontWeight: '800' },
  profileCpTag: { color: '#38bdf8', fontSize: 11.5, fontWeight: '800' },
  profileSub: { color: '#94a3b8', fontSize: 11, marginTop: 3 },
  phenotypeText: { color: '#fbbf24', fontSize: 11, fontWeight: '700', marginTop: 6, lineHeight: 15 },
  tsbBadgeBox: { alignItems: 'flex-end' },
  tsbBadgeTitle: { color: '#64748b', fontSize: 9, fontWeight: '800', marginBottom: 4, letterSpacing: 0.8 },
  tsbPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 20,
    borderWidth: 1,
    backgroundColor: '#060b14',
  },
  tsbDot: { width: 7, height: 7, borderRadius: 4 },
  tsbPillText: { fontSize: 11, fontWeight: '800' },

  kpiRow: { flexDirection: 'row', justifyContent: 'space-between', gap: 8, marginBottom: 14 },
  kpiCard: {
    flex: 1,
    backgroundColor: '#0f172a',
    padding: 12,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: '#1e293b',
    borderTopWidth: 3,
    alignItems: 'center',
  },
  kpiTitle: { color: '#94a3b8', fontSize: 10, fontWeight: '800' },
  kpiValue: { fontSize: 24, fontWeight: '900', marginVertical: 4 },
  kpiSub: { color: '#64748b', fontSize: 9.5, textAlign: 'center' },

  scienceGrid: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'space-between', rowGap: 8 },
  scienceBox: {
    width: '48.5%',
    backgroundColor: '#060b14',
    borderColor: '#1e293b',
    borderWidth: 1,
    borderRadius: 12,
    padding: 10,
  },
  scienceLabel: { color: '#94a3b8', fontSize: 10, fontWeight: '800' },
  scienceVal: { color: '#f8fafc', fontSize: 15, fontWeight: '900', marginTop: 3 },
  scienceHint: { color: '#64748b', fontSize: 9.5, marginTop: 2 },

  miniPill: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 99,
    borderWidth: 1,
    backgroundColor: '#060b14',
  },
  miniPillText: { fontSize: 9.5, fontWeight: '900' },

  chartCard: {
    backgroundColor: '#0f172a',
    padding: 16,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: '#1e293b',
    marginBottom: 14,
    overflow: 'hidden',
  },
  chartHeader: {
    flexDirection: 'column',
    gap: 6,
    marginBottom: 12,
  },
  cardTitle: { color: '#f8fafc', fontSize: 14.5, fontWeight: '800' },
  legendRow: { flexDirection: 'row', gap: 12 },
  legendItem: { flexDirection: 'row', alignItems: 'center', gap: 5 },
  legendDot: { width: 8, height: 8, borderRadius: 4 },
  legendText: { color: '#94a3b8', fontSize: 11, fontWeight: '700' },
  noDataText: { color: '#64748b', textAlign: 'center', marginVertical: 20 },

  zonesCard: {
    backgroundColor: '#0f172a',
    padding: 16,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: '#1e293b',
    marginBottom: 14,
  },
  cardHeaderInline: { flexDirection: 'row', alignItems: 'center', gap: 8, marginBottom: 8 },
  zonesSubtitle: { color: '#94a3b8', fontSize: 11, marginBottom: 12, lineHeight: 16 },
  zoneRow: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 8,
    borderBottomWidth: 1,
    borderBottomColor: '#1e293b',
    gap: 10,
  },
  zoneBadge: { width: 32, height: 26, borderRadius: 6, alignItems: 'center', justifyContent: 'center' },
  zoneBadgeText: { color: '#060b14', fontWeight: '900', fontSize: 11 },
  zoneName: { color: '#e2e8f0', fontSize: 12, fontWeight: '700' },
  zonePct: { color: '#64748b', fontSize: 10 },
  zoneWatts: { color: '#f8fafc', fontSize: 13, fontWeight: '900' },

  aiCard: {
    backgroundColor: '#0f172a',
    padding: 16,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: '#064e3b',
  },
  aiText: { color: '#cbd5e1', fontSize: 13.5, lineHeight: 21 },

  refCard: {
    backgroundColor: '#060b14',
    borderColor: '#1e293b',
    borderWidth: 1,
    borderRadius: 12,
    padding: 11,
    marginBottom: 8,
  },
  refAuthors: { color: '#38bdf8', fontSize: 11.5, fontWeight: '900', flex: 1 },
  gradeBadge: {
    backgroundColor: 'rgba(16,185,129,0.16)',
    borderColor: 'rgba(16,185,129,0.4)',
    borderWidth: 1,
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  gradeBadgeText: { color: '#34d399', fontSize: 9, fontWeight: '800' },
  refTitle: { color: '#f8fafc', fontSize: 11.5, fontWeight: '700', marginTop: 4, lineHeight: 16 },
  refSummary: { color: '#94a3b8', fontSize: 10.5, marginTop: 4, lineHeight: 15 },
  refDoi: { color: '#fbbf24', fontSize: 10, fontWeight: '700', marginTop: 6 },
});
