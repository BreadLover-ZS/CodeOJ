CREATE TABLE question(id BIGINT PRIMARY KEY,title VARCHAR(200),content MEDIUMTEXT,tags TEXT,
 judgeConfig TEXT,judgeCase TEXT,answer TEXT,isDelete INT DEFAULT 0) ENGINE=InnoDB;
CREATE TABLE question_submit(id BIGINT PRIMARY KEY,language VARCHAR(128),code MEDIUMTEXT,judgeInfo TEXT,
 status INT,questionId BIGINT,userId BIGINT,createTime DATETIME(6),isDelete INT DEFAULT 0) ENGINE=InnoDB;
