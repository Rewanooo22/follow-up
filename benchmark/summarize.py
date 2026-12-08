import json,sys
for p in sys.argv[1:]:
    r=json.load(open(p))
    print(p.split('/')[-1],'| cls',r['classification_micro']['p'],r['classification_micro']['r'],r['classification_micro']['f1'],'exact',r['classification_exact_set_match'],'| dl f1',r['deadline_exact_match']['f1'],'invented',r['invented_deadline_rate_on_no_deadline_emails'],'| link acc',r['case_link_accuracy'],'false links',r['false_links'],'| ms',r['latency_ms_mean'],'rss',r['peak_rss_mb'],'| ungrounded',r['evidence_ungrounded_rate'],'leaks',r['sensitive_value_leaks_in_output'],'valid',r['schema_valid_rate'])
    print('   flags',{k:v['f1'] for k,v in r['flags'].items()},'ent',{k:v['f1'] for k,v in r['entities'].items()},'lang',{k:v['f1'] for k,v in r['classification_by_language_micro'].items()},'urgF1',r['urgency_high']['f1'],'sent',r['sentiment_accuracy'])
