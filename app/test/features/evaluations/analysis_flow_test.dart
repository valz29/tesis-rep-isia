import 'package:flutter_test/flutter_test.dart' hide Evaluation;
import 'package:rd_app/app/dependencies.dart';
import 'package:rd_app/core/app_failure.dart';
import 'package:rd_app/features/evaluations/domain/detection_result.dart';
import 'package:rd_app/features/evaluations/domain/evaluation.dart';
import 'package:rd_app/features/evaluations/domain/evaluation_analyzer.dart';
import 'package:rd_app/features/evaluations/domain/evaluation_draft.dart';
import 'package:rd_app/features/evaluations/domain/evaluation_image.dart';
import 'package:rd_app/features/evaluations/presentation/result_screen.dart';

import '../../support/fakes/in_memory_admin_repository.dart';
import '../../support/fakes/in_memory_evaluation_repository.dart';
import '../../support/fakes/in_memory_patient_repository.dart';
import '../../support/fakes/preview_auth_repository.dart';
import '../../support/fixtures.dart';

/// Fails the first call and answers grade 4 afterwards.
class FlakyAnalyzer implements EvaluationAnalyzer {
  final ids = <String>[];
  @override
  Future<DetectionResult?> analyze(Evaluation evaluation) async {
    ids.add(evaluation.id);
    if (ids.length == 1) throw const AppFailure('Sin conexión');
    return DetectionResult(gradoICDR: 4, modelVersion: 'test');
  }
}

void main() {
  testWidgets('A failed analysis stays without result and can be retried', (
    tester,
  ) async {
    final analyzer = FlakyAnalyzer();
    final patients = InMemoryPatientRepository();
    await patients.save(patient);
    final dependencies = AppDependencies(
      authRepository: PreviewAuthRepository(),
      adminRepository: InMemoryAdminRepository(),
      patientRepository: patients,
      evaluationRepository: InMemoryEvaluationRepository(),
      imageRepository: TestImageRepository(),
      analyzer: analyzer,
    );
    final session = dependencies.session;
    await session.auth.login('demo@example.com', 'demo');
    await session.patients.load();
    final pending = (await session.evaluations.prepare(
      EvaluationDraft(patientId: patient.id, ojo: OjoEvaluado.derecho),
      [for (var i = 0; i < 3; i++) EvaluationImage(photo(i))],
      session.auth.personal!.id,
    ))!;
    expect(pending.result, isNull);

    await tester.pumpWidget(
      harness(
        dependencies,
        ResultScreen(evaluacion: pending, sesion: session),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Sin conexión'), findsOneWidget);
    await tester.tap(find.text('Reintentar análisis'));
    await tester.pumpAndSettle();

    expect(find.text('Grado 4'), findsOneWidget);
    expect(find.text('Derivación urgente'), findsOneWidget);
    expect(analyzer.ids, [pending.id, pending.id]);
  });
}
