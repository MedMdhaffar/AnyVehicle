"""Four-class metrics on reviewed final predictions, independent of inference."""
from collections import Counter
import csv
import io

PLATE_CATEGORIES = ('shorta', 'nt', 'tunis', 'idara')
CATEGORY_ALIASES = {'police': 'shorta', 'temporary': 'nt', 'private': 'tunis', 'administration': 'idara'}


def canonical_category(value):
    label = str(value or '').strip().lower()
    label = CATEGORY_ALIASES.get(label, label)
    return label if label in PLATE_CATEGORIES else None


def category_review(record):
    """Return actual, predicted, status; a FALSE verdict alone is not a label."""
    review = record['review']
    if review['verdict'] not in {'TRUE', 'FALSE'}:
        return None, None, 'not_decisively_reviewed'
    predicted = canonical_category(record.get('predicted_label'))
    if predicted is None:
        return None, None, 'unsupported_prediction'
    corrected = review.get('correct_label')
    if review['verdict'] == 'TRUE':
        if corrected and canonical_category(corrected) != predicted:
            return None, predicted, 'conflicting_review'
        return predicted, predicted, 'included'
    if not str(corrected or '').strip():
        return None, predicted, 'missing_correct_label'
    actual = canonical_category(corrected)
    if actual is None:
        return None, predicted, 'unsupported_correct_label'
    if actual == predicted:
        return None, predicted, 'conflicting_review'
    return actual, predicted, 'included'


def ratio(numerator, denominator):
    return numerator / denominator if denominator else 0.0


def plate_category_metrics(records):
    selected = [r for r in records if r['domain'] == 'plate_category' and r['kind'] == 'prediction'
                and str(r.get('predicted_label') or '').strip().lower() not in {'', 'unknown'}]
    matrix = [[0 for _ in PLATE_CATEGORIES] for _ in PLATE_CATEGORIES]
    excluded = Counter()
    for record in selected:
        actual, predicted, status = category_review(record)
        if status != 'included':
            excluded[status] += 1
            continue
        matrix[PLATE_CATEGORIES.index(actual)][PLATE_CATEGORIES.index(predicted)] += 1
    total = sum(map(sum, matrix))
    classes = {}
    for i, category in enumerate(PLATE_CATEGORIES):
        tp = matrix[i][i]
        support = sum(matrix[i])
        predicted_count = sum(row[i] for row in matrix)
        fp, fn = predicted_count - tp, support - tp
        classes[category] = dict(tp=tp, fp=fp, fn=fn, tn=total-tp-fp-fn,
            support=support, predicted_count=predicted_count, precision=ratio(tp, tp+fp),
            recall=ratio(tp, tp+fn), f1=ratio(2*tp, 2*tp+fp+fn))
    macro = {key: sum(row[key] for row in classes.values()) / len(PLATE_CATEGORIES)
             for key in ('precision', 'recall', 'f1')}
    weighted = {key: ratio(sum(row[key]*row['support'] for row in classes.values()), total)
                for key in ('precision', 'recall', 'f1')}
    accuracy = ratio(sum(matrix[i][i] for i in range(len(PLATE_CATEGORIES))), total)
    return dict(labels=list(PLATE_CATEGORIES), confusion_matrix=matrix, classes=classes,
        total_predictions=len(selected), evaluated=total, excluded=dict(excluded),
        excluded_total=sum(excluded.values()), accuracy=accuracy, macro=macro, weighted=weighted,
        micro={key: accuracy for key in ('precision', 'recall', 'f1')},
        zero_division=0, matrix_orientation='rows=actual, columns=predicted')


def export_plate_category_csv(records, *, run_id='', model_filter=''):
    result = plate_category_metrics(records)
    columns = ['run_id', 'model_filter', 'actual_category', 'tp', 'fp', 'fn', 'tn',
               'support', 'predicted_count', 'precision', 'recall', 'f1', 'evaluated',
               'excluded_total', 'accuracy', 'macro_precision', 'macro_recall', 'macro_f1',
               'weighted_precision', 'weighted_recall', 'weighted_f1',
               'micro_precision', 'micro_recall', 'micro_f1', 'zero_division']
    columns += ['excluded_'+key for key in ('not_decisively_reviewed', 'unsupported_prediction',
                'missing_correct_label', 'unsupported_correct_label', 'conflicting_review')]
    columns += ['predicted_'+label for label in PLATE_CATEGORIES]
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for i, category in enumerate(PLATE_CATEGORIES):
        row = dict(run_id=run_id, model_filter=model_filter, actual_category=category,
                   **result['classes'][category], evaluated=result['evaluated'],
                   excluded_total=result['excluded_total'], accuracy=result['accuracy'], zero_division=0)
        for average in ('macro', 'weighted', 'micro'):
            row.update({average+'_'+key: value for key, value in result[average].items()})
        row.update({key: result['excluded'].get(key.removeprefix('excluded_'), 0)
                    for key in columns if key.startswith('excluded_') and key != 'excluded_total'})
        row.update(zip(('predicted_'+label for label in PLATE_CATEGORIES), result['confusion_matrix'][i]))
        for key, value in row.items():
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')):
                row[key] = "'" + value
        writer.writerow(row)
    return '\ufeff' + output.getvalue()
