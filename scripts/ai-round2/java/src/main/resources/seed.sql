INSERT INTO question VALUES(1001,'多组输入求和','每行两个整数，逐行输出和，读至 EOF。',
 '["模拟"]','{"timeLimit":1000,"memoryLimit":262144}','R2_HIDDEN_CASE','R2_PRIVATE_ANSWER',0);
INSERT INTO question_submit VALUES(5001,'java',
 'public class Main { public static void main(String[] args) { java.util.Scanner s=new java.util.Scanner(System.in); System.out.println(s.nextInt()+s.nextInt()); } }',
 '{"verdict":"WA","time":12,"memory":3021}',2,1001,10,UTC_TIMESTAMP(6),0);
INSERT INTO judge_spec(specHash,payload) VALUES('spec-1','{}');
INSERT INTO submission_execution(submissionId,userId,requestKey,requestHash,judgeSpecHash,executionStatus,
 dispatchGeneration,dispatchEventId,activeAttempt,nextRunAt,queuedAt,acceptedAt,recoveryDeadlineAt,
 maxAttempts,maxDispatches,recoveryPolicyVersion,resultVersion,stateVersion)
 VALUES(5001,10,'test-submit','test-hash','spec-1','COMPLETED',1,'event-1',0,UTC_TIMESTAMP(6),
 UTC_TIMESTAMP(6),UTC_TIMESTAMP(6),UTC_TIMESTAMP(6),3,5,1,1,0);
