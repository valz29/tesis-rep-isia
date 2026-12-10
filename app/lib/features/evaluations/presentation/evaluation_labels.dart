import '../domain/evaluation.dart';
import '../domain/evaluation_draft.dart';

extension EyeLabel on OjoEvaluado {
  String get label =>
      this == OjoEvaluado.derecho ? 'Ojo derecho' : 'Ojo izquierdo';
}

const screeningDisclaimer =
    'Resultado de apoyo al tamizaje. No es un diagnóstico.';

const _gradeNames = [
  'Sin retinopatía aparente',
  'Retinopatía diabética no proliferativa leve',
  'Retinopatía diabética no proliferativa moderada',
  'Retinopatía diabética no proliferativa severa',
  'Retinopatía diabética proliferativa',
];

extension EvaluationLabels on Evaluation {
  bool get isUrgent => (result?.gradoICDR ?? 0) >= 3;

  String? get gradeName =>
      result == null ? null : _gradeNames[result!.gradoICDR];

  String get recommendation {
    if (status == EvaluationStatus.notGradable) {
      return 'Repite la captura de las imágenes.';
    }
    final grade = result?.gradoICDR;
    if (grade == null) return 'Sin recomendación disponible.';
    if (isUrgent) return 'Derivación urgente al oftalmólogo.';
    if (grade == 2) return 'Derivar al oftalmólogo.';
    return 'Sin hallazgos referibles. Continuar con los controles indicados.';
  }

  String get statusLabel => switch (status) {
    EvaluationStatus.draft => 'Imágenes pendientes de almacenamiento',
    EvaluationStatus.pendingAnalysis => 'Pendiente de análisis',
    EvaluationStatus.notGradable => 'No graduable',
    EvaluationStatus.completed => 'Evaluación completada',
  };
  String get fechaLabel =>
      '${fecha.day.toString().padLeft(2, '0')}/${fecha.month.toString().padLeft(2, '0')}/${fecha.year} '
      '${fecha.hour.toString().padLeft(2, '0')}:${fecha.minute.toString().padLeft(2, '0')}';
}
