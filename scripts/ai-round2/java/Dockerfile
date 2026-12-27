FROM maven:3.9-eclipse-temurin-8 AS build
WORKDIR /project
COPY pom.xml .
COPY src src
RUN mvn -B -ntp -DskipTests package
FROM eclipse-temurin:8-jre
COPY --from=build /project/target/round2.jar /round2.jar
ENTRYPOINT ["java","-jar","/round2.jar"]
