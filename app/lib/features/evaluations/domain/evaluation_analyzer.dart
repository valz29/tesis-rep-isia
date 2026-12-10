import 'detection_result.dart';
import 'evaluation.dart';

abstract interface class EvaluationAnalyzer {
  /// Returns null when the images are not gradable. Throws [AppFailure] when
  /// no answer could be obtained, so the evaluation stays pending.
  Future<DetectionResult?> analyze(Evaluation evaluation);
}
