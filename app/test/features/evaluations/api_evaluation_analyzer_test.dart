import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart' hide Evaluation;
import 'package:rd_app/core/errors/app_failure.dart';
import 'package:rd_app/features/evaluations/data/repositories/api_evaluation_analyzer.dart';
import 'package:rd_app/features/evaluations/domain/entities/evaluation.dart';
import 'package:rd_app/features/evaluations/domain/entities/evaluation_draft.dart';
import 'package:rd_app/features/evaluations/domain/entities/evaluation_image.dart';

import '../../support/fixtures.dart';

final evaluation = Evaluation(
  id: 'evaluation-1',
  patientId: patient.id,
  ojo: OjoEvaluado.izquierdo,
  imagenes: [for (var i = 0; i < 3; i++) EvaluationImage(photo(i))],
  fecha: DateTime(2026, 1, 1),
  professionalId: 'staff-1',
);

Future<ApiEvaluationAnalyzer> serve(int status, Object body) async {
  final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
  addTearDown(() => server.close(force: true));
  server.listen((request) async {
    await request.drain<void>();
    request.response.statusCode = status;
    request.response.write(jsonEncode(body));
    await request.response.close();
  });
  return ApiEvaluationAnalyzer('http://127.0.0.1:${server.port}');
}

Map<String, Object> completed(int grade) => {
  'status': 'completada',
  'result': {'gradoICDR': grade, 'confianza': 0.8, 'modelVersion': 'test'},
};

void main() {
  test('reads a completed result', () async {
    final analyzer = await serve(200, completed(3));
    expect((await analyzer.analyze(evaluation))!.gradoICDR, 3);
  });

  test('inconclusive analysis has no result', () async {
    final analyzer = await serve(200, {'status': 'no_concluyente'});
    expect(await analyzer.analyze(evaluation), isNull);
  });

  test('rejects grades outside 0-4 and server errors', () async {
    for (final analyzer in [
      await serve(200, completed(7)),
      await serve(503, {'detail': 'x'}),
    ]) {
      await expectLater(
        analyzer.analyze(evaluation),
        throwsA(isA<AppFailure>()),
      );
    }
  });
}
