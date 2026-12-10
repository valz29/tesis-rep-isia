import 'package:flutter/material.dart';

import '../../../app/app_routes.dart';
import '../../../app/session_controller.dart';
import '../../../shared/page_body.dart';
import '../domain/evaluation.dart';
import 'evaluation_labels.dart';
import 'patient_summary.dart';

class ResultScreen extends StatefulWidget {
  final Evaluation evaluacion;
  final SessionController sesion;
  final bool desdeHistorial;
  const ResultScreen({
    super.key,
    required this.evaluacion,
    required this.sesion,
    this.desdeHistorial = false,
  });

  @override
  State<ResultScreen> createState() => _ResultScreenState();
}

class _ResultScreenState extends State<ResultScreen> {
  Evaluation get evaluacion => widget.evaluacion;
  SessionController get sesion => widget.sesion;
  bool get desdeHistorial => widget.desdeHistorial;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final record = sesion.evaluations.byId(evaluacion.id) ?? evaluacion;
      if (record.imagesStored && record.imagenes.isEmpty) {
        sesion.evaluations.loadImages(record.id);
      }
    });
  }

  bool _retrying = false;

  Future<void> _reintentar(BuildContext context) async {
    setState(() => _retrying = true);
    final updated = await sesion.evaluations.retryAnalysis(evaluacion);
    if (mounted) setState(() => _retrying = false);
    if (!context.mounted) return;
    if (updated != null) {
      AppRoutes.prepared(context, updated);
    }
  }

  Future<void> _guardar(BuildContext context) async {
    final ok = await sesion.evaluations.save(evaluacion);
    if (!context.mounted) return;
    if (ok) {
      final messenger = ScaffoldMessenger.of(context);
      AppRoutes.home(context);
      messenger.showSnackBar(
        const SnackBar(
          content: Text('Evaluación e imágenes guardadas correctamente.'),
        ),
      );
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          sesion.evaluations.error ?? 'No se pudo guardar la evaluación',
        ),
      ),
    );
  }

  Widget _photo(
    BuildContext context,
    Evaluation record,
    int i, {
    double height = 135,
  }) {
    final image = record.imagenes.length > i
        ? record.imagenes[i]
        : sesion.evaluations.arrivingImage(record.id, i);
    if (image == null) {
      return SizedBox(
        height: height,
        child: Center(
          child: sesion.evaluations.loadingImagesFor == record.id
              ? const CircularProgressIndicator()
              : const Icon(Icons.image_not_supported_outlined, size: 40),
        ),
      );
    }
    final bytes = image.bytes;
    return InkWell(
      onTap: () => AppRoutes.image(context, bytes, 'Imagen ${i + 1}'),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(8),
        child: Image.memory(
          bytes,
          height: height,
          width: double.infinity,
          fit: BoxFit.contain,
          cacheWidth: 320,
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: sesion.changes,
    builder: (context, _) {
      final record = sesion.evaluations.byId(evaluacion.id) ?? evaluacion;
      final patient = sesion.patients.byId(record.patientId);
      final saved = sesion.evaluations.isSaved(record.id);
      final result = record.result;
      return PopScope(
        canPop: !sesion.evaluations.busy,
        child: Scaffold(
          appBar: AppBar(title: const Text('Resultado')),
          body: PageBody(
            children: [
              Text(
                result == null ? 'Grado —' : 'Grado ${result.gradoICDR}',
                textAlign: TextAlign.center,
                style: const TextStyle(
                  fontSize: 30,
                  fontWeight: FontWeight.bold,
                ),
              ),
              const SizedBox(height: 8),
              Text(record.statusLabel, textAlign: TextAlign.center),
              if (record.isUrgent)
                Card(
                  color: Theme.of(context).colorScheme.errorContainer,
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Text(
                      'Derivación urgente',
                      textAlign: TextAlign.center,
                      style: TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.bold,
                        color: Theme.of(context).colorScheme.onErrorContainer,
                      ),
                    ),
                  ),
                ),
              const SizedBox(height: 8),
              const Text(screeningDisclaimer, textAlign: TextAlign.center),
              if (sesion.evaluations.canAnalyze && !saved) ...[
                if (result != null ||
                    record.status == EvaluationStatus.notGradable)
                  const Text(
                    'Vista previa sin guardar. El historial muestra el resultado que registre el servidor.',
                    textAlign: TextAlign.center,
                  )
                else ...[
                  if (sesion.evaluations.analysisError != null)
                    Text(
                      sesion.evaluations.analysisError!,
                      textAlign: TextAlign.center,
                    ),
                  TextButton(
                    onPressed: sesion.evaluations.busy
                        ? null
                        : () => _reintentar(context),
                    child: const Text('Reintentar análisis'),
                  ),
                ],
              ],
              const SizedBox(height: 24),
              if (sesion.isAdmin && saved)
                OutlinedButton.icon(
                  onPressed: () => AppRoutes.adminEvaluation(context, record),
                  icon: const Icon(Icons.edit_outlined),
                  label: const Text('Editar evaluación'),
                ),
              if (patient != null)
                PatientSummary(paciente: patient, ojo: record.ojo),
              const SizedBox(height: 20),
              Row(
                children: [
                  Expanded(child: _photo(context, record, 0)),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Card(
                      child: Padding(
                        padding: const EdgeInsets.symmetric(
                          vertical: 28,
                          horizontal: 10,
                        ),
                        child: Column(
                          children: [
                            const Text('Confianza'),
                            const SizedBox(height: 10),
                            Text(
                              result?.confianza == null
                                  ? '—'
                                  : '${(result!.confianza! * 100).toStringAsFixed(0)}%',
                              style: const TextStyle(
                                fontSize: 32,
                                fontWeight: FontWeight.bold,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 20),
              if (record.imagesStored && record.imagenes.isEmpty) ...[
                if (sesion.evaluations.loadingImagesFor == record.id)
                  const LinearProgressIndicator(),
                if (sesion.evaluations.imageError != null)
                  Text(sesion.evaluations.imageError!),
                TextButton.icon(
                  onPressed: sesion.evaluations.loadingImagesFor != null
                      ? null
                      : () => sesion.evaluations.loadImages(record.id),
                  icon: const Icon(Icons.refresh),
                  label: const Text('Recuperar imágenes'),
                ),
              ],
              const Text(
                'Las tres imágenes del ojo',
                style: TextStyle(fontWeight: FontWeight.bold),
              ),
              const SizedBox(height: 12),
              Row(
                children: [
                  for (var i = 0; i < 3; i++)
                    Expanded(
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 4),
                        child: Column(
                          children: [
                            _photo(context, record, i, height: 76),
                            const SizedBox(height: 6),
                            Text(
                              'Imagen ${i + 1}',
                              style: const TextStyle(fontSize: 12),
                            ),
                          ],
                        ),
                      ),
                    ),
                ],
              ),
              const SizedBox(height: 24),
              const Text(
                'Descripción',
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
              ),
              const SizedBox(height: 6),
              Text(
                record.status == EvaluationStatus.draft
                    ? 'Se conserva la información de la evaluación. Las fotografías aún no están almacenadas en la nube.'
                    : result == null
                    ? 'Sin resultado disponible.'
                    : '${record.gradeName}\nVersión del modelo: ${result.modelVersion}',
              ),
              const SizedBox(height: 20),
              const Text(
                'Recomendación',
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
              ),
              const SizedBox(height: 6),
              Text(record.recommendation),
              if (record.observaciones != null) ...[
                const SizedBox(height: 20),
                const Text(
                  'Observaciones',
                  style: TextStyle(fontWeight: FontWeight.bold),
                ),
                const SizedBox(height: 6),
                Text(record.observaciones!),
              ],
              const SizedBox(height: 20),
              Text(
                record.fechaLabel,
                style: const TextStyle(color: Colors.black54),
              ),
              const SizedBox(height: 24),
              Row(
                children: [
                  Expanded(
                    child: FilledButton(
                      onPressed:
                          saved || sesion.evaluations.busy || sesion.isAdmin
                          ? null
                          : () => _guardar(context),
                      child: Text(
                        sesion.evaluations.busy && !_retrying
                            ? 'Guardando…'
                            : saved
                            ? 'Guardado'
                            : 'Guardar',
                      ),
                    ),
                  ),
                  if (!sesion.isAdmin) ...[
                    const SizedBox(width: 12),
                    Expanded(
                      child: OutlinedButton(
                        onPressed: sesion.evaluations.busy
                            ? null
                            : () => AppRoutes.newEvaluation(context),
                        child: const Text('Nueva evaluación'),
                      ),
                    ),
                  ],
                ],
              ),
              if (sesion.evaluations.busy && !_retrying) ...[
                const SizedBox(height: 16),
                const LinearProgressIndicator(),
                const SizedBox(height: 8),
                const Text(
                  'Guardando la evaluación y subiendo las tres imágenes. '
                  'La espera depende de la conexión y del tamaño de las fotos.',
                  textAlign: TextAlign.center,
                ),
              ],
              const SizedBox(height: 12),
              TextButton(
                onPressed: sesion.evaluations.busy
                    ? null
                    : () {
                        if (desdeHistorial) {
                          Navigator.pop(context);
                        } else {
                          Navigator.of(context).popUntil((r) => r.isFirst);
                        }
                      },
                child: Text(
                  desdeHistorial ? 'Volver al historial' : 'Volver al inicio',
                ),
              ),
              const SizedBox(height: 12),
            ],
          ),
        ),
      );
    },
  );
}
