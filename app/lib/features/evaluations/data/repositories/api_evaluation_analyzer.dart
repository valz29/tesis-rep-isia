import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import '../../../../core/errors/app_failure.dart';
import '../../domain/entities/detection_result.dart';
import '../../domain/entities/evaluation.dart';
import '../../domain/entities/evaluation_draft.dart';
import '../../domain/repositories/evaluation_analyzer.dart';

/// Client for `POST /evaluations`. The evaluation id is the idempotency key, so
/// retrying the same evaluation never creates a second analysis.
class ApiEvaluationAnalyzer implements EvaluationAnalyzer {
  final Uri _endpoint;
  final Duration timeout;

  ApiEvaluationAnalyzer(
    String baseUrl, {
    this.timeout = const Duration(seconds: 30),
  }) : _endpoint = Uri.parse(
         baseUrl.endsWith('/') ? baseUrl : '$baseUrl/',
       ).resolve('evaluations');

  @override
  Future<DetectionResult?> analyze(Evaluation evaluation) async {
    final client = HttpClient();
    try {
      return await _send(client, evaluation).timeout(timeout);
    } on AppFailure {
      rethrow;
    } on TimeoutException {
      throw const AppFailure('El análisis tardó demasiado. Reintenta.');
    } on IOException {
      throw const AppFailure('No hay conexión con el servidor de análisis');
    } catch (_) {
      throw const AppFailure('El servidor devolvió una respuesta no válida');
    } finally {
      client.close(force: true);
    }
  }

  Future<DetectionResult?> _send(
    HttpClient client,
    Evaluation evaluation,
  ) async {
    final boundary = 'retinazo-${evaluation.id}';
    final body = BytesBuilder();
    void text(String value) => body.add(utf8.encode(value));

    final eye = evaluation.ojo == OjoEvaluado.derecho ? 'OD' : 'OI';
    text('--$boundary\r\n');
    text('Content-Disposition: form-data; name="eye"\r\n\r\n$eye\r\n');
    for (var i = 0; i < evaluation.imagenes.length; i++) {
      text('--$boundary\r\n');
      text(
        'Content-Disposition: form-data; name="images"; filename="$i.img"\r\n'
        'Content-Type: application/octet-stream\r\n\r\n',
      );
      body.add(evaluation.imagenes[i].bytes);
      text('\r\n');
    }
    text('--$boundary--\r\n');

    final bytes = body.takeBytes();
    final request = await client.postUrl(_endpoint);
    request.headers.set('Idempotency-Key', evaluation.id);
    request.headers.contentType = ContentType(
      'multipart',
      'form-data',
      parameters: {'boundary': boundary},
    );
    request.contentLength = bytes.length;
    request.add(bytes);
    final response = await request.close();
    final payload = await utf8.decodeStream(response);
    if (response.statusCode != HttpStatus.ok) {
      throw const AppFailure('No se pudo completar el análisis. Reintenta.');
    }

    final json = jsonDecode(payload) as Map<String, dynamic>;
    if (json['status'] == 'no_concluyente') return null;
    if (json['status'] != 'completada') {
      throw const AppFailure('El servidor devolvió una respuesta no válida');
    }
    final result = json['result'] as Map<String, dynamic>;
    return DetectionResult(
      gradoICDR: result['gradoICDR'] as int,
      confianza: (result['confianza'] as num?)?.toDouble(),
      modelVersion: result['modelVersion'] as String,
    );
  }
}
